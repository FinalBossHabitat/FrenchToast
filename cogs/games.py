"""끝말잇기와 타자 연습."""

from __future__ import annotations

import asyncio
import random
import time
from pathlib import Path

import discord
from discord.ext import commands

DATA_DIR = Path(__file__).resolve().parent.parent / "data"


def _load_lines(filename: str) -> list[str]:
    try:
        return [line.strip() for line in (DATA_DIR / filename).read_text(encoding="utf-8").splitlines() if line.strip()]
    except OSError:
        return []


def _phoneme_count(text: str) -> int:
    count = 0
    for char in text:
        code = ord(char) - 0xAC00
        if 0 <= code < 11172:
            _, remainder = divmod(code, 28)
            count += 2 if remainder == 0 else 3
        else:
            count += 1
    return count


def _accuracy(expected: str, actual: str) -> float:
    # OliveToast 방식과 같이 두 문장의 최장 공통 부분열을 기준으로 정확도를 계산한다.
    previous = [0] * (len(actual) + 1)
    for left in expected:
        current = [0]
        for index, right in enumerate(actual, start=1):
            current.append(previous[index - 1] + 1 if left == right else max(previous[index], current[-1]))
        previous = current
    return previous[-1] / max(len(expected), len(actual), 1) * 100


class WordLobby(discord.ui.View):
    def __init__(self, cog: "Games", channel_id: int, owner_id: int) -> None:
        super().__init__(timeout=120)
        self.cog = cog
        self.channel_id = channel_id
        self.owner_id = owner_id
        self.players = [owner_id]
        self.message: discord.Message | None = None

    async def on_timeout(self) -> None:
        if self.cog.word_games.get(self.channel_id, {}).get("view") is self:
            self.cog.word_games.pop(self.channel_id, None)
            if self.message:
                try:
                    await self.message.edit(content="참가 모집 시간이 지나 끝말잇기를 취소했어요.", view=None)
                except discord.HTTPException:
                    pass

    @discord.ui.button(label="참가하기", style=discord.ButtonStyle.primary)
    async def join(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.user.id in self.players:
            if interaction.user.id == self.owner_id:
                await interaction.response.send_message("주최자는 참가를 취소할 수 없어요.", ephemeral=True)
                return
            self.players.remove(interaction.user.id)
            notice = "참가를 취소했어요."
        else:
            self.players.append(interaction.user.id)
            notice = "게임에 참가했어요."
        await interaction.response.send_message(notice, ephemeral=True)
        await self._refresh(interaction)

    @discord.ui.button(label="게임 시작", style=discord.ButtonStyle.success)
    async def start(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("주최자만 게임을 시작할 수 있어요.", ephemeral=True)
            return
        if self.channel_id not in self.cog.word_games:
            await interaction.response.send_message("게임을 찾을 수 없어요.", ephemeral=True)
            return
        await interaction.response.defer()
        await self.cog._start_word_game(interaction.channel, self)

    @discord.ui.button(label="취소", style=discord.ButtonStyle.danger)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("주최자만 게임을 취소할 수 있어요.", ephemeral=True)
            return
        self.cog.word_games.pop(self.channel_id, None)
        self.stop()
        await interaction.response.edit_message(content="끝말잇기 참가 모집을 취소했어요.", embed=None, view=None)

    async def _refresh(self, interaction: discord.Interaction) -> None:
        mentions = " ".join(f"<@{user_id}>" for user_id in self.players)
        await interaction.message.edit(content=f"끝말잇기 참가자를 모집 중이에요.\n현재 참가자: {mentions}", view=self)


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
            await ctx.reply("이 채널에서 진행 중인 끝말잇기가 있어요.", mention_author=False)
            return
        if not self.words:
            await ctx.reply("단어 목록을 읽지 못했어요.", mention_author=False)
            return
        view = WordLobby(self, ctx.channel.id, ctx.author.id)
        self.word_games[ctx.channel.id] = {"lobby": True}
        view.message = await ctx.reply(f"끝말잇기 참가자를 모집 중이에요.\n현재 참가자: {ctx.author.mention}", view=view, mention_author=False)

    async def _start_word_game(self, channel: discord.abc.Messageable, view: WordLobby) -> None:
        if len(view.players) == 1:
            players = [view.players[0], self.bot.user.id if self.bot.user else 0]
            bot_player = players[1]
        else:
            players = list(view.players)
            bot_player = None
        starters = [word for word in self.words if self.words_by_first.get(word[-1])]
        word = random.choice(starters or tuple(self.words))
        game: dict[str, object] = {
            "players": players, "bot_player": bot_player, "turn": 0,
            "used": {word}, "last": word, "activity": time.monotonic(), "view": view,
        }
        self.word_games[view.channel_id] = game
        view.stop()
        if view.message:
            await view.message.edit(content="끝말잇기를 시작했어요!", view=None)
        await channel.send(f"끝말잇기를 시작해요! 첫 단어는 **{word}**\n<@{players[0]}> 차례예요. `{word[-1]}`(으)로 시작하는 단어를 입력하세요. 각 차례는 60초예요.", allowed_mentions=discord.AllowedMentions(users=True))
        asyncio.create_task(self._expire_turn(channel, view.channel_id, game))

    async def _expire_turn(self, channel: discord.abc.Messageable, channel_id: int, game: dict[str, object]) -> None:
        while self.word_games.get(channel_id) is game:
            remaining = 60 - (time.monotonic() - float(game["activity"]))
            if remaining > 0:
                await asyncio.sleep(remaining)
                continue
            players = game["players"]
            loser = players[game["turn"]]
            players.pop(game["turn"])
            if len(players) <= 1:
                self.word_games.pop(channel_id, None)
                if game["bot_player"] == loser:
                    await channel.send("제가 시간 안에 단어를 잇지 못했어요. 참가자 승리! 🎉")
                else:
                    winner = players[0] if players else None
                    if winner == game["bot_player"]:
                        await channel.send(f"<@{loser}> 시간 초과로 탈락했어요. 제가 이겼어요! 🎉")
                    else:
                        await channel.send(f"<@{loser}> 시간 초과로 탈락했어요. <@{winner}> 승리! 🎉")
                return
            game["turn"] %= len(players)
            game["activity"] = time.monotonic()
            await channel.send(f"<@{loser}> 시간 초과로 탈락했어요. 다음은 <@{players[game['turn']]}> 차례예요.")

    @commands.command(name="타자", aliases=["타자연습"])
    async def start_typing(self, ctx: commands.Context) -> None:
        if ctx.author.id in self.typing_games:
            await ctx.reply("타자 연습이 이미 진행 중이에요. 문장을 입력하거나 `+타자취소`로 취소하세요.", mention_author=False)
            return
        if not self.sentences:
            await ctx.reply("문장 자료를 읽지 못했어요.", mention_author=False)
            return
        sentence = random.choice(self.sentences)
        await ctx.reply(f"> {sentence}", mention_author=False)
        self.typing_games[ctx.author.id] = {
            "channel": ctx.channel.id, "sentence": sentence, "started": time.monotonic(),
        }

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
            speed = _phoneme_count(message.content) / elapsed * 60
            accuracy = _accuracy(expected, message.content)
            embed = discord.Embed(title="타자 연습", color=self.bot.embed_color)
            embed.description = f"타수: {speed:.0f}\n정확도: {accuracy:.2f}%"
            await message.reply(embed=embed, mention_author=False)
            return

        game = self.word_games.get(message.channel.id)
        if not game or game.get("lobby") or message.content.startswith("+"):
            return
        players = game["players"]
        current_id = players[game["turn"]]
        if message.author.id != current_id:
            return
        word = message.content.strip().lower()
        last = str(game["last"])
        used = game["used"]
        if word not in self.words:
            await message.reply("사전에 없는 단어예요. 다시 입력해 주세요.", mention_author=False)
            return
        if len(word) < 2 or word[0] != last[-1]:
            await message.reply(f"`{last[-1]}`(으)로 시작하는 단어를 입력해 주세요.", mention_author=False)
            return
        if word in used:
            await message.reply("이미 사용한 단어예요. 다른 단어를 입력해 주세요.", mention_author=False)
            return
        continuations = [candidate for candidate in self.words_by_first.get(word[-1], []) if candidate not in used]
        if not continuations:
            await message.reply(f"**{word}**은 한방 단어라 사용할 수 없어요. 다른 단어를 입력해 주세요.", mention_author=False)
            return
        used.add(word)
        game["last"] = word
        game["activity"] = time.monotonic()
        game["turn"] = (game["turn"] + 1) % len(players)

        if players[game["turn"]] == game["bot_player"]:
            candidates = [
                candidate for candidate in self.words_by_first.get(word[-1], [])
                if candidate not in used
                and any(next_word not in used and next_word != candidate for next_word in self.words_by_first.get(candidate[-1], []))
            ]
            if not candidates:
                self.word_games.pop(message.channel.id, None)
                await message.reply(f"**{word}**! 제가 이을 수 있는 단어가 없어요. 참가자 승리! 🎉", mention_author=False)
                return
            reply = random.choice(candidates)
            used.add(reply)
            game["last"] = reply
            game["activity"] = time.monotonic()
            game["turn"] = (game["turn"] + 1) % len(players)
            await message.reply(f"**{reply}**! <@{players[game['turn']]}> 차례예요. `{reply[-1]}`(으)로 이어주세요.", mention_author=False, allowed_mentions=discord.AllowedMentions(users=True))
        else:
            await message.channel.send(f"<@{players[game['turn']]}> 차례예요. `{word[-1]}`(으)로 이어주세요.", allowed_mentions=discord.AllowedMentions(users=True))


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Games(bot))
