"""서버별 음성 음악 재생."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import shlex
import shutil
import tempfile
import time
from collections import deque
from dataclasses import dataclass
from urllib.parse import urlparse

import discord
import yt_dlp
from discord.ext import commands

log = logging.getLogger(__name__)


def _prepare_cookiefile() -> str | None:
    """Copy Render's read-only secret file to writable ephemeral storage."""
    secret_path = os.getenv("YOUTUBE_COOKIES_FILE")
    if not secret_path:
        return None
    if not os.path.isfile(secret_path):
        log.warning("YOUTUBE_COOKIES_FILE 경로에 파일이 없습니다: %s", secret_path)
        return None
    try:
        fd, writable_path = tempfile.mkstemp(prefix="frenchtoast-youtube-cookies-", suffix=".txt")
        os.close(fd)
        shutil.copyfile(secret_path, writable_path)
        os.chmod(writable_path, 0o600)
        log.info("YouTube 쿠키 파일을 임시 쓰기 가능 경로에 준비했습니다.")
        return writable_path
    except OSError:
        log.exception("YouTube 쿠키 파일을 임시 경로에 복사하지 못했습니다.")
        return None


class YtDlpLogger:
    """Keep yt-dlp's warnings visible in the bot's deployment logs."""

    def debug(self, message: str) -> None:
        if message.startswith("[debug]"):
            log.debug("yt-dlp %s", message)

    def warning(self, message: str) -> None:
        log.warning("yt-dlp %s", message)

    def error(self, message: str) -> None:
        log.error("yt-dlp %s", message)

YDL_OPTIONS = {
    "format": "bestaudio/best",
    "quiet": True,
    "no_warnings": False,
    "noplaylist": True,
    "default_search": "ytsearch",
    "skip_download": True,
    "source_address": "0.0.0.0",
    "logger": YtDlpLogger(),
    "verbose": True,
    # YouTube increasingly requires a signed-in session from hosted IPs.
    # Configure this as a secret file path in the deployment environment.
    "cookiefile": _prepare_cookiefile(),
    # Use the JavaScript challenge runtime installed by the deployment image.
    "js_runtimes": {"node": {}},
}
MAX_QUEUE = 50
SEARCH_RESULTS = 5


@dataclass
class Track:
    title: str
    webpage_url: str
    duration: int | None
    requester: str


@dataclass
class GuildPlayer:
    guild_id: int
    text_channel: discord.abc.Messageable
    queue: deque[Track]
    voice: discord.VoiceClient | None = None
    current: Track | None = None
    repeat: str = "off"  # off, track, queue
    speed: float = 1.0
    paused: bool = False
    started_at: float = 0.0
    position: float = 0.0
    seek_position: float = 0.0
    task: asyncio.Task | None = None
    done: asyncio.Event | None = None
    skipped: bool = False


def _extract(query: str, *, search: bool = False, limit: int = 1):
    options = dict(YDL_OPTIONS)
    if search:
        options["default_search"] = f"ytsearch{limit}"
    log.info("YouTube 추출 시작 (yt-dlp %s)", yt_dlp.version.__version__)
    with yt_dlp.YoutubeDL(options) as ydl:
        return ydl.extract_info(query, download=False)


def _requires_cookies(error: Exception) -> bool:
    message = str(error).lower()
    return "sign in to confirm" in message or "not a bot" in message


def _youtube_error_hint(error: Exception) -> str:
    if _requires_cookies(error):
        if YDL_OPTIONS["cookiefile"]:
            return " YouTube 인증 쿠키가 만료됐을 수 있어요. 운영자가 쿠키 파일을 갱신해야 합니다."
        return " YouTube가 서버 요청을 봇으로 판단했어요. 운영자가 YOUTUBE_COOKIES_FILE에 유효한 cookies.txt를 설정해야 합니다."
    if "failed to extract any player response" in str(error).lower():
        return " yt-dlp 업데이트 후에도 계속되면 YouTube 응답이 호스팅 서버에서 차단되는지 배포 로그를 확인해 주세요."
    return " YouTube 링크나 서버 로그를 확인해 주세요."


def _format_duration(seconds: int | None) -> str:
    if seconds is None:
        return "길이 알 수 없음"
    return f"{seconds // 60}:{seconds % 60:02d}"


def _atempo(speed: float) -> str:
    # FFmpeg atempo accepts each stage in [0.5, 2.0].
    parts: list[str] = []
    while speed > 2:
        parts.append("atempo=2.0")
        speed /= 2
    while speed < 0.5:
        parts.append("atempo=0.5")
        speed /= 0.5
    parts.append(f"atempo={speed:.2f}")
    return ",".join(parts)


class SearchSelect(discord.ui.Select):
    def __init__(self, cog: "Music", player: GuildPlayer, requester: discord.Member, results: list[dict]):
        self.cog = cog
        self.player = player
        self.requester = requester
        self.results = results
        options = [
            discord.SelectOption(
                label=str(item.get("title", "제목 없음"))[:100],
                description=f"{_format_duration(item.get('duration'))} · YouTube"[:100],
                value=str(index),
            )
            for index, item in enumerate(results)
        ]
        super().__init__(placeholder="재생할 곡을 선택하세요", options=options)

    async def callback(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.requester.id:
            await interaction.response.send_message("검색한 사람만 곡을 선택할 수 있어요.", ephemeral=True)
            return
        item = self.results[int(self.values[0])]
        track = self.cog._track(item, self.requester.display_name)
        try:
            await self.cog._enqueue(self.player, track)
        except commands.CommandError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        await interaction.response.edit_message(content=f"✅ **{track.title}** 을(를) 재생 목록에 추가했어요.", view=None)


class SearchView(discord.ui.View):
    def __init__(self, cog: "Music", player: GuildPlayer, requester: discord.Member, results: list[dict]):
        super().__init__(timeout=60)
        self.add_item(SearchSelect(cog, player, requester, results))

    async def on_timeout(self) -> None:
        for item in self.children:
            item.disabled = True


class Music(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.players: dict[int, GuildPlayer] = {}

    def _player(self, ctx: commands.Context) -> GuildPlayer:
        player = self.players.get(ctx.guild.id)
        if player is None:
            player = GuildPlayer(ctx.guild.id, ctx.channel, deque())
            self.players[ctx.guild.id] = player
        else:
            player.text_channel = ctx.channel
        return player

    def _track(self, item: dict, requester: str) -> Track:
        return Track(
            title=str(item.get("title") or "제목 없음"),
            webpage_url=str(item.get("webpage_url") or item.get("url") or ""),
            duration=int(item["duration"]) if item.get("duration") is not None else None,
            requester=requester,
        )

    async def _ensure_voice(self, ctx: commands.Context, player: GuildPlayer) -> bool:
        if not isinstance(ctx.author, discord.Member) or not ctx.author.voice or not ctx.author.voice.channel:
            await ctx.reply("먼저 음성 채널에 들어가 주세요.", mention_author=False)
            return False
        target = ctx.author.voice.channel
        if ctx.voice_client and ctx.voice_client.is_connected():
            if ctx.voice_client.channel != target:
                await ctx.voice_client.move_to(target)
            player.voice = ctx.voice_client
        else:
            player.voice = await target.connect()
        return True

    async def _enqueue(self, player: GuildPlayer, track: Track) -> None:
        if len(player.queue) >= MAX_QUEUE:
            raise commands.CommandError(f"재생 목록은 최대 {MAX_QUEUE}곡까지 추가할 수 있어요.")
        player.queue.append(track)
        if player.task is None or player.task.done():
            player.task = asyncio.create_task(self._play_loop(player))

    async def _play_loop(self, player: GuildPlayer) -> None:
        while player.queue and player.voice and player.voice.is_connected():
            track = player.queue.popleft()
            player.current = track
            player.position = 0
            player.skipped = False
            try:
                info = await asyncio.to_thread(_extract, track.webpage_url)
                stream_url = info.get("url")
                if not stream_url:
                    raise RuntimeError("오디오 스트림을 찾지 못했습니다")
                headers = "\r\n".join(
                    f"{key}: {value}" for key, value in info.get("http_headers", {}).items()
                )
                before_options = (
                    f"-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5 "
                    f"-ss {player.seek_position:.2f}"
                )
                if headers:
                    before_options += f" -headers {shlex.quote(headers + chr(13) + chr(10))}"
                source = discord.FFmpegPCMAudio(
                    stream_url,
                    before_options=before_options,
                    options=f"-vn -af {_atempo(player.speed)}",
                )
                player.seek_position = 0
                player.done = asyncio.Event()
                done_event = player.done
                loop = self.bot.loop
                await player.text_channel.send(
                    f"🎵 재생 중: **{track.title}** · {_format_duration(track.duration)} · {track.requester}"
                )
                if player.skipped:
                    source.cleanup()
                    continue
                player.started_at = time.monotonic()
                player.voice.play(
                    source,
                    after=lambda error: loop.call_soon_threadsafe(done_event.set),
                )
                await done_event.wait()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.exception("음악 재생 실패 guild=%s", player.guild_id)
                try:
                    detail = _youtube_error_hint(exc)
                    await player.text_channel.send(
                        f"⚠️ **{track.title}** 재생에 실패해 다음 곡으로 넘어갈게요.{detail}"
                    )
                except discord.HTTPException:
                    pass
            else:
                if not player.skipped:
                    if player.repeat == "track":
                        player.queue.appendleft(track)
                    elif player.repeat == "queue":
                        player.queue.append(track)
            finally:
                player.current = None
                player.done = None
                player.position = 0
        if not player.queue:
            player.current = None

    @commands.command(name="참가", aliases=["join"])
    @commands.guild_only()
    async def join(self, ctx: commands.Context):
        player = self._player(ctx)
        if await self._ensure_voice(ctx, player):
            await ctx.reply(f"🔊 {player.voice.channel.mention}에 참가했어요.", mention_author=False)

    @commands.command(name="재생", aliases=["play"])
    @commands.guild_only()
    async def play(self, ctx: commands.Context, *, query: str):
        if not isinstance(ctx.author, discord.Member) or not ctx.author.voice:
            await ctx.reply("먼저 음성 채널에 들어가 주세요.", mention_author=False)
            return
        player = self._player(ctx)
        if not await self._ensure_voice(ctx, player):
            return
        if re.match(r"https?://", query, re.I):
            parsed = urlparse(query)
            if parsed.netloc.lower() not in {"youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be", "music.youtube.com"}:
                await ctx.reply("현재는 YouTube 링크만 지원해요.", mention_author=False)
                return
            try:
                info = await asyncio.to_thread(_extract, query)
                if info.get("entries"):
                    info = next((entry for entry in info["entries"] if entry), None)
                if not info:
                    raise ValueError("검색 결과 없음")
            except Exception as exc:
                await ctx.reply(
                    f"링크 정보를 가져오지 못했어요.{_youtube_error_hint(exc)}",
                    mention_author=False,
                )
                return
            track = self._track(info, ctx.author.display_name)
            await self._enqueue(player, track)
            await ctx.reply(f"✅ **{track.title}** 을(를) 재생 목록에 추가했어요.", mention_author=False)
        else:
            try:
                info = await asyncio.to_thread(_extract, query, search=True, limit=SEARCH_RESULTS)
                results = [entry for entry in info.get("entries", []) if entry]
            except Exception as exc:
                log.exception("YouTube 검색 실패 guild=%s", ctx.guild.id)
                if _requires_cookies(exc):
                    await ctx.reply(
                        "YouTube가 서버 요청을 봇으로 판단해 검색을 차단했어요. "
                        "운영자가 YOUTUBE_COOKIES_FILE에 유효한 cookies.txt를 설정해야 합니다.",
                        mention_author=False,
                    )
                    return
                results = []
            if not results:
                await ctx.reply("검색 결과가 없어요. 다른 검색어로 시도해 주세요.", mention_author=False)
                return
            await ctx.reply("검색 결과에서 곡을 골라 주세요.", view=SearchView(self, player, ctx.author, results), mention_author=False)

    @commands.command(name="일시정지", aliases=["pause"])
    @commands.guild_only()
    async def pause(self, ctx: commands.Context):
        player = self.players.get(ctx.guild.id)
        if player and player.voice and player.voice.is_playing():
            player.position += (time.monotonic() - player.started_at) * player.speed
            player.voice.pause()
            player.paused = True
            await ctx.reply("⏸️ 일시정지했어요.", mention_author=False)
        else:
            await ctx.reply("재생 중인 곡이 없어요.", mention_author=False)

    @commands.command(name="계속", aliases=["resume", "재개"])
    @commands.guild_only()
    async def resume(self, ctx: commands.Context):
        player = self.players.get(ctx.guild.id)
        if player and player.voice and player.voice.is_paused():
            player.voice.resume()
            player.started_at = time.monotonic()
            player.paused = False
            await ctx.reply("▶️ 재생을 이어갈게요.", mention_author=False)
        else:
            await ctx.reply("일시정지된 곡이 없어요.", mention_author=False)

    @commands.command(name="배속", aliases=["speed"])
    @commands.guild_only()
    async def speed(self, ctx: commands.Context, rate: float):
        if not 0.5 <= rate <= 2.0:
            await ctx.reply("배속은 0.5부터 2.0까지 설정할 수 있어요.", mention_author=False)
            return
        player = self.players.get(ctx.guild.id)
        if not player or not player.current:
            await ctx.reply("재생 중인 곡이 없어요.", mention_author=False)
            return
        was_paused = player.voice.is_paused()
        if player.voice.is_playing() or was_paused:
            if not was_paused:
                player.position += (time.monotonic() - player.started_at) * player.speed
            player.seek_position = player.position
            track = player.current
            player.queue.appendleft(track)
            player.skipped = True
            player.voice.stop()
            player.speed = rate
            if player.done:
                player.done.set()
        else:
            player.speed = rate
        await ctx.reply(f"⏩ 배속을 {rate:g}배로 설정했어요. 곡 재시작 시 적용돼요.", mention_author=False)

    @commands.command(name="스킵", aliases=["skip"])
    @commands.guild_only()
    async def skip(self, ctx: commands.Context):
        player = self.players.get(ctx.guild.id)
        if player and player.current:
            player.skipped = True
            if player.voice and (player.voice.is_playing() or player.voice.is_paused()):
                player.voice.stop()
            if player.done:
                player.done.set()
            await ctx.reply("⏭️ 다음 곡으로 넘어갈게요.", mention_author=False)
        else:
            await ctx.reply("스킵할 곡이 없어요.", mention_author=False)

    @commands.command(name="반복", aliases=["repeat"])
    @commands.guild_only()
    async def repeat(self, ctx: commands.Context, mode: str = "목록"):
        modes = {"끄기": "off", "곡": "track", "목록": "queue", "off": "off", "track": "track", "queue": "queue"}
        player = self.players.get(ctx.guild.id)
        if not player:
            await ctx.reply("음악 재생 목록이 없어요.", mention_author=False)
            return
        if mode.lower() not in modes:
            await ctx.reply("사용법: `ㅍ반복 끄기|곡|목록`", mention_author=False)
            return
        player.repeat = modes[mode.lower()]
        label = {"off": "끔", "track": "곡 반복", "queue": "목록 반복"}[player.repeat]
        await ctx.reply(f"🔁 반복 모드: **{label}**", mention_author=False)

    @commands.command(name="목록", aliases=["queue", "재생목록"])
    @commands.guild_only()
    async def queue(self, ctx: commands.Context):
        player = self.players.get(ctx.guild.id)
        if not player or (not player.current and not player.queue):
            await ctx.reply("재생 목록이 비어 있어요.", mention_author=False)
            return
        lines = []
        if player.current:
            lines.append(f"▶️ **지금 재생 중** · {player.current.title} ({_format_duration(player.current.duration)}) · {player.speed:g}배")
        for index, track in enumerate(list(player.queue)[:15], start=1):
            lines.append(f"{index}. {track.title} ({_format_duration(track.duration)}) · {track.requester}")
        remaining = len(player.queue) - 15
        if remaining > 0:
            lines.append(f"외 {remaining}곡")
        embed = discord.Embed(title="🎶 재생 목록", description="\n".join(lines), color=self.bot.embed_color)
        embed.set_footer(text=f"대기 {len(player.queue)}곡 · 반복 {player.repeat}")
        await ctx.reply(embed=embed, mention_author=False)

    @commands.command(name="퇴장", aliases=["stop"])
    @commands.guild_only()
    async def leave(self, ctx: commands.Context):
        player = self.players.pop(ctx.guild.id, None)
        if not ctx.voice_client:
            await ctx.reply("음성 채널에 참가해 있지 않아요.", mention_author=False)
            return
        if player:
            player.queue.clear()
            if player.task and not player.task.done():
                player.task.cancel()
        await ctx.voice_client.disconnect(force=True)
        await ctx.reply("👋 음성 채널에서 나왔어요.", mention_author=False)

    async def cog_unload(self) -> None:
        for player in self.players.values():
            if player.task and not player.task.done():
                player.task.cancel()
            if player.voice and player.voice.is_connected():
                await player.voice.disconnect(force=True)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Music(bot))
