"""서버별 Lavalink 음악 재생."""

from __future__ import annotations

import asyncio
import logging
from collections import deque
from dataclasses import dataclass
from urllib.parse import urlparse

import discord
import wavelink
from discord.ext import commands

log = logging.getLogger(__name__)
MAX_QUEUE = 50
SEARCH_RESULTS = 5


@dataclass
class Track:
    playable: wavelink.Playable
    requester: str

    @property
    def title(self) -> str:
        return self.playable.title or "제목 없음"

    @property
    def webpage_url(self) -> str:
        return self.playable.uri or ""

    @property
    def duration(self) -> int | None:
        if self.playable.is_stream:
            return None
        return int(self.playable.length / 1000)


@dataclass
class GuildPlayer:
    guild_id: int
    text_channel: discord.abc.Messageable
    queue: deque[Track]
    voice: wavelink.Player | None = None
    current: Track | None = None
    repeat: str = "off"  # off, track, queue
    speed: float = 1.0
    paused: bool = False
    seek_position: float = 0.0
    task: asyncio.Task | None = None
    done: asyncio.Event | None = None
    skipped: bool = False
    playback_error: str | None = None


def _format_duration(seconds: int | None) -> str:
    if seconds is None:
        return "길이 알 수 없음"
    return f"{seconds // 60}:{seconds % 60:02d}"


def _search_tracks(result: list[wavelink.Playable] | wavelink.Playlist) -> list[wavelink.Playable]:
    if isinstance(result, wavelink.Playlist):
        return list(result.tracks)
    return list(result)


class SearchSelect(discord.ui.Select):
    def __init__(self, cog: "Music", player: GuildPlayer, requester: discord.Member, results: list[wavelink.Playable]):
        self.cog = cog
        self.player = player
        self.requester = requester
        self.results = results
        options = [
            discord.SelectOption(
                label=(track.title or "제목 없음")[:100],
                description=f"{_format_duration(None if track.is_stream else int(track.length / 1000))} · YouTube"[:100],
                value=str(index),
            )
            for index, track in enumerate(results)
        ]
        super().__init__(placeholder="재생할 곡을 선택하세요", options=options)

    async def callback(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.requester.id:
            await interaction.response.send_message("검색한 사람만 곡을 선택할 수 있어요.", ephemeral=True)
            return
        track = Track(self.results[int(self.values[0])], self.requester.display_name)
        try:
            await self.cog._enqueue(self.player, track)
        except commands.CommandError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        await interaction.response.edit_message(content=f"✅ **{track.title}** 을(를) 재생 목록에 추가했어요.", view=None)


class SearchView(discord.ui.View):
    def __init__(self, cog: "Music", player: GuildPlayer, requester: discord.Member, results: list[wavelink.Playable]):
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

    async def _ensure_voice(self, ctx: commands.Context, player: GuildPlayer) -> bool:
        if not isinstance(ctx.author, discord.Member) or not ctx.author.voice or not ctx.author.voice.channel:
            await ctx.reply("먼저 음성 채널에 들어가 주세요.", mention_author=False)
            return False
        target = ctx.author.voice.channel
        voice = ctx.voice_client
        if voice and isinstance(voice, wavelink.Player) and voice.connected:
            if voice.channel != target:
                await voice.disconnect()
                voice = await target.connect(cls=wavelink.Player)
        else:
            voice = await target.connect(cls=wavelink.Player)
        player.voice = voice
        return True

    async def _enqueue(self, player: GuildPlayer, track: Track) -> None:
        if len(player.queue) >= MAX_QUEUE:
            raise commands.CommandError(f"재생 목록은 최대 {MAX_QUEUE}곡까지 추가할 수 있어요.")
        player.queue.append(track)
        if player.task is None or player.task.done():
            player.task = asyncio.create_task(self._play_loop(player))

    async def _play_loop(self, player: GuildPlayer) -> None:
        while player.queue and player.voice and player.voice.connected:
            track = player.queue.popleft()
            player.current = track
            player.skipped = False
            player.playback_error = None
            player.done = asyncio.Event()
            try:
                if player.speed != 1.0:
                    filters = player.voice.filters
                    filters.timescale.set(speed=player.speed, pitch=1.0, rate=1.0)
                    await player.voice.set_filters(filters)
                else:
                    await player.voice.set_filters()
                await player.voice.play(track.playable, start=max(0, int(player.seek_position * 1000)))
                player.seek_position = 0
                await player.text_channel.send(
                    f"🎵 재생 중: **{track.title}** · {_format_duration(track.duration)} · {track.requester}"
                )
                await player.done.wait()
                if player.playback_error:
                    raise RuntimeError(player.playback_error)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Lavalink 음악 재생 실패 guild=%s", player.guild_id)
                try:
                    await player.text_channel.send(f"⚠️ **{track.title}** 재생에 실패해 다음 곡으로 넘어갈게요.")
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
                player.playback_error = None
        if not player.queue:
            player.current = None

    @commands.Cog.listener()
    async def on_wavelink_track_end(self, payload: wavelink.TrackEndEventPayload) -> None:
        if payload.player is None:
            return
        player = self.players.get(payload.player.guild.id)
        if player and player.current and player.done and payload.track.encoded == player.current.playable.encoded:
            player.done.set()

    @commands.Cog.listener()
    async def on_wavelink_track_exception(self, payload: wavelink.TrackExceptionEventPayload) -> None:
        if payload.player is None:
            return
        player = self.players.get(payload.player.guild.id)
        if player and player.current and player.done and payload.track.encoded == player.current.playable.encoded:
            player.playback_error = getattr(payload.exception, "cause", None) or "Lavalink 트랙 오류"
            player.done.set()

    @commands.Cog.listener()
    async def on_wavelink_track_stuck(self, payload: wavelink.TrackStuckEventPayload) -> None:
        if payload.player is None:
            return
        player = self.players.get(payload.player.guild.id)
        if player and player.current and player.done and payload.track.encoded == player.current.playable.encoded:
            player.playback_error = "오디오 스트림이 멈췄어요."
            player.done.set()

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
        if query.startswith(("http://", "https://")):
            parsed = urlparse(query)
            if parsed.netloc.lower() not in {"youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be", "music.youtube.com", "youtube-nocookie.com", "www.youtube-nocookie.com"}:
                await ctx.reply("현재는 YouTube 링크만 지원해요.", mention_author=False)
                return
        player = self._player(ctx)
        if not await self._ensure_voice(ctx, player):
            return
        try:
            result = await wavelink.Playable.search(query, source=wavelink.TrackSource.YouTube)
            results = _search_tracks(result)
        except wavelink.LavalinkLoadException:
            log.exception("Lavalink 검색 실패 guild=%s", ctx.guild.id)
            await ctx.reply("Lavalink에서 곡을 찾지 못했어요. 노드와 YouTube 플러그인 로그를 확인해 주세요.", mention_author=False)
            return
        except Exception:
            log.exception("Lavalink 연결/검색 실패 guild=%s", ctx.guild.id)
            await ctx.reply("Lavalink에 연결할 수 없어요. 봇과 Lavalink 서비스 설정을 확인해 주세요.", mention_author=False)
            return
        if not results:
            await ctx.reply("검색 결과가 없어요. 다른 검색어나 링크로 시도해 주세요.", mention_author=False)
            return
        if query.startswith(("http://", "https://")):
            track = Track(results[0], ctx.author.display_name)
            await self._enqueue(player, track)
            await ctx.reply(f"✅ **{track.title}** 을(를) 재생 목록에 추가했어요.", mention_author=False)
            return
        results = results[:SEARCH_RESULTS]
        await ctx.reply("검색 결과에서 곡을 골라 주세요.", view=SearchView(self, player, ctx.author, results), mention_author=False)

    @commands.command(name="일시정지", aliases=["pause"])
    @commands.guild_only()
    async def pause(self, ctx: commands.Context):
        player = self.players.get(ctx.guild.id)
        if player and player.voice and player.current and player.voice.playing:
            await player.voice.pause(True)
            player.paused = True
            await ctx.reply("⏸️ 일시정지했어요.", mention_author=False)
        else:
            await ctx.reply("재생 중인 곡이 없어요.", mention_author=False)

    @commands.command(name="계속", aliases=["resume", "재개"])
    @commands.guild_only()
    async def resume(self, ctx: commands.Context):
        player = self.players.get(ctx.guild.id)
        if player and player.voice and player.voice.paused:
            await player.voice.pause(False)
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
        if not player or not player.current or not player.voice:
            await ctx.reply("재생 중인 곡이 없어요.", mention_author=False)
            return
        filters = player.voice.filters
        if rate == 1.0:
            filters.timescale.reset()
        else:
            filters.timescale.set(speed=rate, pitch=1.0, rate=1.0)
        await player.voice.set_filters(filters)
        player.speed = rate
        await ctx.reply(f"⏩ 배속을 {rate:g}배로 설정했어요.", mention_author=False)

    @commands.command(name="스킵", aliases=["skip"])
    @commands.guild_only()
    async def skip(self, ctx: commands.Context):
        player = self.players.get(ctx.guild.id)
        if player and player.current:
            player.skipped = True
            if player.voice and player.voice.playing:
                await player.voice.stop()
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
        if player:
            player.queue.clear()
            if player.task and not player.task.done():
                player.task.cancel()
        if not ctx.voice_client:
            await ctx.reply("음성 채널에 참가해 있지 않아요.", mention_author=False)
            return
        await ctx.voice_client.disconnect(force=True)
        await ctx.reply("👋 음성 채널에서 나왔어요.", mention_author=False)

    async def cog_unload(self) -> None:
        for player in self.players.values():
            if player.task and not player.task.done():
                player.task.cancel()


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Music(bot))
