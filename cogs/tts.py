"""Edge TTS layered over the guild's shared music audio mixer."""

from __future__ import annotations

import asyncio
import logging
import os
import tempfile

import discord
import edge_tts
from edge_tts.exceptions import ConnectionClosedBeforeAudio
from discord.ext import commands

from cogs.audio_mixer import AudioMixer
from cogs.music import Music

log = logging.getLogger(__name__)
MAX_TEXT_LENGTH = 280
MAX_PITCH = 5
DEFAULT_RATE = 10
MIN_RATE = -50
MAX_RATE = 100
VOICES = {
    "sunhi": ("ko-KR-SunHiNeural", "선희 · 여성"),
    "jimin": ("ko-KR-JiMinNeural", "지민 · 여성"),
    "seohyeon": ("ko-KR-SeoHyeonNeural", "서현 · 여성"),
    "soonbok": ("ko-KR-SoonBokNeural", "순복 · 여성"),
    "yujin": ("ko-KR-YuJinNeural", "유진 · 여성"),
    "injoon": ("ko-KR-InJoonNeural", "인준 · 남성"),
    "hyunsu": ("ko-KR-HyunsuNeural", "현수 · 남성"),
    "bongjin": ("ko-KR-BongJinNeural", "봉진 · 남성"),
    "gookmin": ("ko-KR-GookMinNeural", "국민 · 남성"),
}
DEFAULT_VOICE = "sunhi"
MIN_SYNTHESIS_INTERVAL = 0.5


class _TemporaryPCMAudio(discord.FFmpegPCMAudio):
    def __init__(self, path: str) -> None:
        self.path = path
        super().__init__(path, before_options="-nostdin -loglevel error")

    def cleanup(self) -> None:
        super().cleanup()
        try:
            os.unlink(self.path)
        except FileNotFoundError:
            pass


class TextToSpeech(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._channel_cache: dict[int, int | None] = {}
        self._user_cache: dict[int, dict[str, dict[str, object]]] = {}
        self._locks: dict[int, asyncio.Lock] = {}
        # Edge TTS is an unofficial shared endpoint. Sending a new websocket
        # request for every chat message at once can trigger burst failures.
        self._synthesis_lock = asyncio.Lock()
        self._last_synthesis_started = 0.0
        self._tasks: set[asyncio.Task] = set()

    async def _channel_id(self, guild_id: int) -> int | None:
        if guild_id not in self._channel_cache:
            settings = await self.bot.storage.get(guild_id)
            self._channel_cache[guild_id] = settings.get("tts_channel")
        return self._channel_cache[guild_id]

    async def _user_settings(self, guild_id: int) -> dict[str, dict[str, object]]:
        if guild_id not in self._user_cache:
            settings = await self.bot.storage.get(guild_id)
            raw = settings.get("tts_users", {})
            self._user_cache[guild_id] = raw if isinstance(raw, dict) else {}
        return self._user_cache[guild_id]

    async def _get_music_player(self, guild_id: int):
        music = self.bot.get_cog("Music")
        if not isinstance(music, Music):
            return None
        return music.players.get(guild_id)

    @commands.command(name="tts")
    @commands.guild_only()
    async def tts_toggle(self, ctx: commands.Context, action: str = "") -> None:
        if action not in {"켜기", "끄기"}:
            await ctx.reply("사용법: `ㅍtts 켜기` 또는 `ㅍtts 끄기`", mention_author=False)
            return
        if action == "켜기":
            self._channel_cache[ctx.guild.id] = ctx.channel.id
            await self.bot.storage.update(ctx.guild.id, tts_channel=ctx.channel.id)
            await ctx.reply(f"🔊 {ctx.channel.mention} 채팅을 음성 채널에서 읽을게요.", mention_author=False)
        else:
            self._channel_cache[ctx.guild.id] = None
            await self.bot.storage.update(ctx.guild.id, tts_channel=None)
            await ctx.reply("🔇 채팅 TTS를 껐어요.", mention_author=False)

    @commands.command(name="tts목소리")
    @commands.guild_only()
    async def set_voice(self, ctx: commands.Context, voice_name: str = "") -> None:
        if not voice_name:
            rows = [f"`{key}` — {label}" for key, (_voice, label) in VOICES.items()]
            await ctx.reply("사용 가능한 한국어 목소리\n" + "\n".join(rows) + "\n설정: `ㅍtts목소리 sunhi`", mention_author=False)
            return
        key = voice_name.lower()
        if key not in VOICES:
            await ctx.reply("목소리 이름을 확인해 주세요. `ㅍtts목소리`로 목록을 볼 수 있어요.", mention_author=False)
            return
        users = await self._user_settings(ctx.guild.id)
        lock = self._locks.setdefault(ctx.guild.id, asyncio.Lock())
        async with lock:
            prefs = dict(users.get(str(ctx.author.id), {}))
            prefs["voice"] = key
            users[str(ctx.author.id)] = prefs
            await self.bot.storage.update(ctx.guild.id, tts_users=users)
        await ctx.reply(f"🎙️ TTS 목소리를 **{VOICES[key][1]}**로 설정했어요.", mention_author=False)

    @commands.command(name="tts높낮이")
    @commands.guild_only()
    async def set_pitch(self, ctx: commands.Context, pitch: int) -> None:
        if not -MAX_PITCH <= pitch <= MAX_PITCH:
            await ctx.reply("높낮이는 -5부터 +5까지 설정할 수 있어요.", mention_author=False)
            return
        users = await self._user_settings(ctx.guild.id)
        lock = self._locks.setdefault(ctx.guild.id, asyncio.Lock())
        async with lock:
            prefs = dict(users.get(str(ctx.author.id), {}))
            prefs["pitch"] = pitch
            users[str(ctx.author.id)] = prefs
            await self.bot.storage.update(ctx.guild.id, tts_users=users)
        await ctx.reply(f"🎚️ TTS 높낮이를 **{pitch:+d}**로 설정했어요.", mention_author=False)

    @commands.command(name="tts속도")
    @commands.guild_only()
    async def set_rate(self, ctx: commands.Context, rate: int | None = None) -> None:
        if rate is None:
            users = await self._user_settings(ctx.guild.id)
            prefs = users.get(str(ctx.author.id), {})
            current = int(prefs.get("rate", DEFAULT_RATE))
            await ctx.reply(
                f"현재 말하기 속도는 **{current:+d}%**예요. 설정 범위: {MIN_RATE:+d}%~{MAX_RATE:+d}%\n"
                "설정: `ㅍtts속도 15`",
                mention_author=False,
            )
            return
        if not MIN_RATE <= rate <= MAX_RATE:
            await ctx.reply(f"말하기 속도는 {MIN_RATE}부터 +{MAX_RATE}까지 설정할 수 있어요.", mention_author=False)
            return
        users = await self._user_settings(ctx.guild.id)
        lock = self._locks.setdefault(ctx.guild.id, asyncio.Lock())
        async with lock:
            prefs = dict(users.get(str(ctx.author.id), {}))
            prefs["rate"] = rate
            users[str(ctx.author.id)] = prefs
            await self.bot.storage.update(ctx.guild.id, tts_users=users)
        await ctx.reply(f"⏩ TTS 말하기 속도를 **{rate:+d}%**로 설정했어요.", mention_author=False)

    @commands.command(name="tts설정")
    @commands.guild_only()
    async def show_settings(self, ctx: commands.Context) -> None:
        users = await self._user_settings(ctx.guild.id)
        prefs = users.get(str(ctx.author.id), {})
        key = str(prefs.get("voice", DEFAULT_VOICE))
        voice_label = VOICES.get(key, VOICES[DEFAULT_VOICE])[1]
        pitch = int(prefs.get("pitch", 0))
        rate = int(prefs.get("rate", DEFAULT_RATE))
        channel_id = await self._channel_id(ctx.guild.id)
        channel = ctx.guild.get_channel(channel_id) if channel_id else None
        await ctx.reply(
            f"채널 TTS: {channel.mention if channel else '꺼짐'}\n내 목소리: **{voice_label}** · 높낮이 **{pitch:+d}** · 속도 **{rate:+d}%**",
            mention_author=False,
        )

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.guild is None or message.author.bot or not message.content.strip():
            return
        if message.content.startswith(str(self.bot.command_prefix)):
            return
        try:
            channel_id = await self._channel_id(message.guild.id)
        except Exception:
            log.exception("TTS 설정을 읽지 못했어요 guild=%s", message.guild.id)
            return
        if channel_id != message.channel.id:
            return

        player = await self._get_music_player(message.guild.id)
        if not player or not player.voice or not player.voice.is_connected() or not isinstance(player.mixer, AudioMixer):
            return
        member = message.guild.get_member(message.author.id)
        if not member or not member.voice or member.voice.channel != player.voice.channel:
            return

        content = message.content.strip()
        if len(content) > MAX_TEXT_LENGTH:
            content = content[:MAX_TEXT_LENGTH]
        content = content.replace("@everyone", "everyone").replace("@here", "here")
        task = asyncio.create_task(self._synthesize_and_play(message, player, content))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _synthesize_and_play(self, message: discord.Message, player, text: str) -> None:
        try:
            users = await self._user_settings(message.guild.id)
            prefs = users.get(str(message.author.id), {})
            voice_key = str(prefs.get("voice", DEFAULT_VOICE)).lower()
            voice = VOICES.get(voice_key, VOICES[DEFAULT_VOICE])[0]
            pitch_value = max(-MAX_PITCH, min(MAX_PITCH, int(prefs.get("pitch", 0))))
            rate_value = max(MIN_RATE, min(MAX_RATE, int(prefs.get("rate", DEFAULT_RATE))))
            # Keep requests across all guilds from opening concurrently. The
            # service intermittently closes burst connections before audio.
            async with self._synthesis_lock:
                loop = asyncio.get_running_loop()
                wait_for_slot = MIN_SYNTHESIS_INTERVAL - (loop.time() - self._last_synthesis_started)
                if wait_for_slot > 0:
                    await asyncio.sleep(wait_for_slot)
                self._last_synthesis_started = loop.time()
                fallback_voice = VOICES[DEFAULT_VOICE][0]
                if voice == fallback_voice:
                    fallback_voice = VOICES["injoon"][0]
                audio = bytearray()
                for candidate, retries in ((voice, 2), (fallback_voice, 1)):
                    try:
                        communicate = edge_tts.Communicate(
                            text,
                            candidate,
                            pitch=f"{pitch_value * 10:+d}Hz",
                            rate=f"{rate_value:+d}%",
                            max_retries=retries,
                            retry_delay=1.0,
                        )
                        candidate_audio = bytearray()
                        async for chunk in communicate.stream():
                            if chunk["type"] == "audio":
                                candidate_audio.extend(chunk["data"])
                    except ConnectionClosedBeforeAudio:
                        if candidate == fallback_voice:
                            raise
                        log.warning(
                            "Edge TTS 기본 음성 연결 실패, 대체 음성 재시도 guild=%s voice=%s fallback=%s",
                            message.guild.id,
                            candidate,
                            fallback_voice,
                        )
                        continue
                    audio = candidate_audio
                    if candidate != voice:
                        log.info(
                            "Edge TTS 대체 음성 사용 guild=%s requested=%s used=%s",
                            message.guild.id,
                            voice,
                            candidate,
                        )
                    break
            if not audio:
                log.warning("Edge TTS가 오디오를 반환하지 않았어요 guild=%s", message.guild.id)
                return

            if not player.voice or not player.voice.is_connected() or not isinstance(player.mixer, AudioMixer):
                return
            with tempfile.NamedTemporaryFile(prefix="frenchtoast-tts-", suffix=".mp3", delete=False) as tmp:
                tmp.write(audio)
                path = tmp.name
            try:
                source = _TemporaryPCMAudio(path)
                player.mixer.add(source, asyncio.get_running_loop())
                if not player.voice.is_playing() and not player.voice.is_paused():
                    player.voice.play(player.mixer)
                log.info(
                    "Edge TTS 오디오 믹서 입력 완료 guild=%s user=%s bytes=%d voice_playing=%s",
                    message.guild.id,
                    message.author.id,
                    len(audio),
                    player.voice.is_playing(),
                )
            except Exception:
                try:
                    os.unlink(path)
                except FileNotFoundError:
                    pass
                raise
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # Avoid a traceback for every transient websocket close while
            # retaining the failure type and configured voice for diagnosis.
            log.warning(
                "Edge TTS 생성/믹서 입력 실패 guild=%s user=%s voice=%s error=%s detail=%s",
                message.guild.id,
                message.author.id,
                voice if "voice" in locals() else "unknown",
                type(exc).__name__,
                str(exc),
                exc_info=log.isEnabledFor(logging.DEBUG),
            )

    async def cog_unload(self) -> None:
        for task in self._tasks:
            task.cancel()


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(TextToSpeech(bot))
