"""끝말잇기와 타자 연습."""

from __future__ import annotations

import asyncio
import random
import time
from difflib import SequenceMatcher
from pathlib import Path

import discord
from discord.ext import commands

DATA_DIR = Path(__file__).resolve().parent.parent / "data"


def _load_lines(filename: str) -> list[str]:
    try:
        return [line.strip() for line in (DATA_DIR / filename).read_text(encoding="utf-8").splitlines() if line.strip()]
    except OSError:
        return []


class Games(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.words = set(_load_lines("korean_words.txt"))
        self.words_by_first: dict[str, list[str]] = {}
        for word in self.words:
            if len(word) >= 2:
                self.words_by_first.setdefault(word[0], []).append(word)
        self.sentences = _load_lines("korean_sentences.txt")
        self.word_games: dict[int, dict[str, object]] = {}
        self.typing_games: dict[int, dict[str, object]] = {}

    @commands.command(name="끝말잇기")
    async def start_word_game(self, ctx: commands.Context) -> None:
        if ctx.channel.id in self.word_games:
            await ctx.reply("이 채널에서 끝말잇기가 이미 진행 중이에요.", mention_author=False)
            return

        # 봇이 이어갈 수 있는 단어만 시작 단어로 고른다.
        starters = [w for w in self.words if len(w) >= 2 and self.words_by_first.get(w[-1])]
        if not starters:
            await ctx.reply("단어 목록을 읽지 못했어요.", mention_author=False)
            return
        word = random.choice(starters)
        game = {"user": ctx.author.id, "used": {word}, "last": word, "activity": time.monotonic()}
        self.word_games[ctx.channel.id] = game
        asyncio.create_task(self._expire_word_game(ctx.channel, game))
        await ctx.reply(f"끝말잇기를 시작해요! 제가 먼저 할게요: **{word}**\n`{word[-1]}`(으)로 시작하는 단어를 입력하세요. 60초 동안 입력이 없으면 종료돼요.", mention_author=False)

    def _next_words(self, letter: str) -> list[str]:
        return self.words_by_first.get(letter, [])

    async def _expire_word_game(self, channel: discord.abc.Messageable, game: dict[str, object]) -> None:
        while self.word_games.get(channel.id) is game:
            remaining = 60 - (time.monotonic() - float(game["activity"]))
            if remaining > 0:
                await asyncio.sleep(remaining)
                continue
            self.word_games.pop(channel.id, None)
            await channel.send("60초 동안 입력이 없어 끝말잇기를 종료했어요.")
            return

    @commands.command(name="타자", aliases=["타자연습"])
    async def start_typing(self, ctx: commands.Context) -> None:
        if ctx.author.id in self.typing_games:
            await ctx.reply("타자 연습이 이미 진행 중이에요. 문장을 입력해 마무리하거나 `+타자취소`를 사용하세요.", mention_author=False)
            return
        if not self.sentences:
            await ctx.reply("문장 자료를 읽지 못했어요.", mention_author=False)
            return
        sentence = random.choice(self.sentences)
        self.typing_games[ctx.author.id] = {"channel": ctx.channel.id, "sentence": sentence, "started": time.monotonic()}
        await ctx.reply(f"아래 문장을 그대로 입력하세요.\n> {sentence}", mention_author=False)

    @commands.command(name="타자취소")
    async def cancel_typing(self, ctx: commands.Context) -> None:
        if self.typing_games.pop(ctx.author.id, None) is None:
            await ctx.reply("진행 중인 타자 연습이 없어요.", mention_author=False)
            return
        await ctx.reply("타자 연습을 취소했어요.", mention_author=False)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot:
            return

        typing = self.typing_games.get(message.author.id)
        if typing and typing["channel"] == message.channel.id:
            self.typing_games.pop(message.author.id, None)
            expected = str(typing["sentence"])
            elapsed = max(time.monotonic() - float(typing["started"]), 0.1)
            accuracy = SequenceMatcher(None, expected, message.content).ratio() * 100
            speed = len(message.content.replace(" ", "")) / elapsed * 60
            await message.reply(f"⌨️ 타자 연습 결과\n정확도: **{accuracy:.1f}%** · 속도: **{speed:.0f}타/분**", mention_author=False)
            return

        game = self.word_games.get(message.channel.id)
        if not game or game["user"] != message.author.id:
            return
        if time.monotonic() - float(game["activity"]) > 60:
            self.word_games.pop(message.channel.id, None)
            await message.reply("60초 동안 입력이 없어 끝말잇기를 종료했어요. 다시 `+끝말잇기`로 시작할 수 있어요.", mention_author=False)
            return
        word = message.content.strip().lower()
        if word.startswith("+"):
            return
        used = game["used"]
        last = str(game["last"])
        if word not in self.words:
            await message.reply("사전에 없는 단어예요. 다시 입력해 주세요.", mention_author=False)
            return
        if len(word) < 2 or word[0] != last[-1]:
            await message.reply(f"`{last[-1]}`(으)로 시작하는 단어를 입력해 주세요.", mention_author=False)
            return
        if word in used:
            await message.reply("이미 사용한 단어예요. 다른 단어를 입력해 주세요.", mention_author=False)
            return

        used.add(word)
        game["last"] = word
        game["activity"] = time.monotonic()
        candidates = [candidate for candidate in self._next_words(word[-1]) if candidate not in used]
        if not candidates:
            self.word_games.pop(message.channel.id, None)
            await message.reply(f"**{word}**! 제가 이었어요. 더 이을 단어가 없어 게임이 끝났어요. 승리! 🎉", mention_author=False)
            return

        reply = random.choice(candidates)
        used.add(reply)
        game["last"] = reply
        game["activity"] = time.monotonic()
        await message.reply(f"**{reply}**! `{reply[-1]}`(으)로 이어주세요. 60초 동안 입력이 없으면 종료돼요.", mention_author=False)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Games(bot))
