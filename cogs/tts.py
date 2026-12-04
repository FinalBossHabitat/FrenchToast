"""Edge TTS layered over the guild's shared music audio mixer."""

from __future__ import annotations

import asyncio
import contextvars
import logging
import queue
import threading

import discord
import edge_tts
from edge_tts import communicate as edge_communicate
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
EMOTIONS = {"기본": None, "슬픔": "sad"}

# edge-tts currently has no public express-as option. Keep the small SSML
# adaptation scoped to the current async task so parallel requests don't leak
# emotion settings into one another.
_EDGE_STYLE: contextvars.ContextVar[str | None] = contextvars.ContextVar("edge_tts_style", default=None)
_base_mkssml = edge_communicate.mkssml


def _mkssml_with_style(config, text) -> str:
    ssml = _base_mkssml(config, text)
    style = _EDGE_STYLE.get()
    if style:
        ssml = ssml.replace(
            "xmlns='http://www.w3.org/2001/10/synthesis'",
            "xmlns='http://www.w3.org/2001/10/synthesis' "
            "xmlns:mstts='https://www.w3.org/2001/mstts'",
            1,
        )
        ssml = ssml.replace("<prosody ", f"<mstts:express-as style='{style}'><prosody ", 1)
        ssml = ssml.replace("</prosody></voice>", "</prosody></mstts:express-as></voice>", 1)
    return ssml


edge_communicate.mkssml = _mkssml_with_style


class _StreamingPCMAudio(discord.FFmpegPCMAudio):
    """Decode incrementally supplied MP3 bytes from FFmpeg's stdin pipe."""

    def __init__(self) -> None:
        self._chunks: queue.Queue[bytes | None] = queue.Queue()
        self._input = _QueuedMP3Input(self._chunks)
        self._input_finished = threading.Event()
        self._state_lock = threading.Lock()
        self._cleanup_lock = threading.Lock()
        self._cleaned = False
        super().__init__(self._input, before_options="-nostdin -loglevel error", pipe=True)
        if self._process.stdin is None:
            self.cleanup()
            raise RuntimeError("FFmpeg 입력 파이프를 열지 못했어요.")

    def write(self, data: bytes) -> None:
        with self._state_lock:
            if not self._input_finished.is_set():
                self._chunks.put(data)

    def finish_input(self) -> None:
        with self._state_lock:
            if not self._input_finished.is_set():
                self._input_finished.set()
                self._chunks.put(None)

    def cleanup(self) -> None:
        with self._cleanup_lock:
            if self._cleaned:
                return
            self._cleaned = True
            self.finish_input()
            super().cleanup()


class _QueuedMP3Input:
    """File-like input consumed by discord.py's FFmpeg stdin writer thread."""

    def __init__(self, chunks: queue.Queue[bytes | None]) -> None:
        self._chunks = chunks

    def read(self, _size: int = -1) -> bytes:
        chunk = self._chunks.get()
        return chunk or b""


class TextToSpeech(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._channel_cache: dict[int, int | None] = {}
        self._user_cache: dict[int, dict[str, dict[str, object]]] = {}
        self._locks: dict[int, asyncio.Lock] = {}
        # Bound concurrent requests without making every guild wait for the
        # previous message's entire synthesis to finish.
        self._synthesis_semaphore = asyncio.Semaphore(3)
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

    @commands.command(name="tts감정")
    @commands.guild_only()
    async def set_emotion(self, ctx: commands.Context, emotion: str = "") -> None:
        if emotion not in EMOTIONS:
            await ctx.reply("사용법: `ㅍtts감정 기본` 또는 `ㅍtts감정 슬픔` (슬픔은 인준 음성)", mention_author=False)
            return
        users = await self._user_settings(ctx.guild.id)
        lock = self._locks.setdefault(ctx.guild.id, asyncio.Lock())
        async with lock:
            prefs = dict(users.get(str(ctx.author.id), {}))
            prefs["emotion"] = emotion
            users[str(ctx.author.id)] = prefs
            await self.bot.storage.update(ctx.guild.id, tts_users=users)
        description = "기본" if emotion == "기본" else "슬픔 · 인준 음성"
        await ctx.reply(f"🎭 TTS 감정을 **{description}**으로 설정했어요.", mention_author=False)

    @commands.command(name="tts설정")
    @commands.guild_only()
    async def show_settings(self, ctx: commands.Context) -> None:
        users = await self._user_settings(ctx.guild.id)
        prefs = users.get(str(ctx.author.id), {})
        key = str(prefs.get("voice", DEFAULT_VOICE))
        voice_label = VOICES.get(key, VOICES[DEFAULT_VOICE])[1]
        pitch = int(prefs.get("pitch", 0))
        rate = int(prefs.get("rate", DEFAULT_RATE))
        emotion = str(prefs.get("emotion", "기본"))
        channel_id = await self._channel_id(ctx.guild.id)
        channel = ctx.guild.get_channel(channel_id) if channel_id else None
        await ctx.reply(
            f"채널 TTS: {channel.mention if channel else '꺼짐'}\n내 목소리: **{voice_label}** · 높낮이 **{pitch:+d}** · 속도 **{rate:+d}%** · 감정 **{emotion}**",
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
            emotion = str(prefs.get("emotion", "기본"))
            style = EMOTIONS.get(emotion)
            if style:
                # InJoon is the Korean standard voice with documented style support.
                voice = VOICES["injoon"][0]
            pitch_value = max(-MAX_PITCH, min(MAX_PITCH, int(prefs.get("pitch", 0))))
            rate_value = max(MIN_RATE, min(MAX_RATE, int(prefs.get("rate", DEFAULT_RATE))))
            if not player.voice or not player.voice.is_connected() or not isinstance(player.mixer, AudioMixer):
                return
            loop = asyncio.get_running_loop()
            source = None
            total_bytes = 0
            fallback_voice = VOICES[DEFAULT_VOICE][0] if voice != VOICES[DEFAULT_VOICE][0] else VOICES["injoon"][0]
            async with self._synthesis_semaphore:
                for candidate in (voice, fallback_voice) if style is None else (voice,):
                    style_token = _EDGE_STYLE.set(style)
                    try:
                        communicate = edge_tts.Communicate(
                            text,
                            candidate,
                            pitch=f"{pitch_value * 10:+d}Hz",
                            rate=f"{rate_value:+d}%",
                            max_retries=2,
                            retry_delay=0.5,
                        )
                        async for chunk in communicate.stream():
                            if chunk["type"] != "audio":
                                continue
                            if source is None:
                                source = _StreamingPCMAudio()
                                player.mixer.add(source, loop)
                                if not player.voice.is_playing() and not player.voice.is_paused():
                                    player.voice.play(player.mixer)
                            await asyncio.to_thread(source.write, chunk["data"])
                            total_bytes += len(chunk["data"])
                        break
                    except ConnectionClosedBeforeAudio:
                        if source is not None or candidate == fallback_voice or style is not None:
                            raise
                        log.warning("Edge TTS 음성 연결 실패, 대체 음성 재시도 guild=%s voice=%s", message.guild.id, candidate)
                    finally:
                        _EDGE_STYLE.reset(style_token)
            if source is None:
                log.warning("Edge TTS가 오디오를 반환하지 않았어요 guild=%s", message.guild.id)
                return
            await asyncio.to_thread(source.finish_input)
            log.info(
                "Edge TTS 스트리밍 완료 guild=%s user=%s bytes=%d voice_playing=%s",
                message.guild.id,
                message.author.id,
                total_bytes,
                player.voice.is_playing(),
            )
        except asyncio.CancelledError:
            if "source" in locals() and source is not None:
                source.cleanup()
            raise
        except Exception as exc:
            if "source" in locals() and source is not None:
                source.cleanup()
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
