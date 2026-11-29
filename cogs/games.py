"""끝말잇기와 타자 연습."""

from __future__ import annotations

import asyncio
import random
import time
from pathlib import Path

import discord
from discord.ext import commands

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
ZERO_WIDTH_SPACE = "\u200b"

def _initial_variants(syllable: str) -> set[str]:
    """Return syllables connected by the Korean initial-sound rule (두음법칙)."""
    if not syllable or not (0xAC00 <= ord(syllable) <= 0xD7A3):
        return {syllable}
    code = ord(syllable) - 0xAC00
    initial, rest = divmod(code, 588)
    vowel, final = divmod(rest, 28)
    # ㄴ/ㄹ change to ㅇ before 이, 야, 여, 요, 유; ㄹ also does so before
    # 얘, 예. Elsewhere ㄹ changes to ㄴ. Keep both directions available.
    allowed_to_ieung = {2, 3, 6, 7, 12, 17, 20}
    initials = {initial}
    if initial == 5:  # ㄹ
        initials.add(2)  # ㄹ → ㄴ
        if vowel in allowed_to_ieung:
            initials.add(11)  # ㅇ
    elif initial == 2 and vowel in {6, 7, 12, 17, 20}:
        initials.add(11)  # ㄴ → ㅇ
    variants = {chr(0xAC00 + onset * 588 + vowel * 28 + final) for onset in initials}
    # Invert the mapping too: a final ㄴ/ㅇ may link to the corresponding ㄹ/ㄴ word.
    if initial == 11 and vowel in allowed_to_ieung:
        variants.add(chr(0xAC00 + 5 * 588 + vowel * 28 + final))
    if initial == 11 and vowel in {6, 7, 12, 17, 20}:
        variants.add(chr(0xAC00 + 2 * 588 + vowel * 28 + final))
    if initial == 2 and vowel not in allowed_to_ieung:
        variants.add(chr(0xAC00 + 5 * 588 + vowel * 28 + final))
    return variants


def _can_follow(last: str, word: str) -> bool:
    return len(last) > 0 and len(word) > 0 and word[0] in _initial_variants(last[-1])


def _load_lines(filename: str) -> list[str]:
    try:
        return [line.strip() for line in (DATA_DIR / filename).read_text(encoding="utf-8").splitlines() if line.strip()]
    except OSError:
        return []


def _load_combo_edges(filename: str) -> list[tuple[str, str]]:
    edges: list[tuple[str, str]] = []
    try:
        lines = (DATA_DIR / filename).read_text(encoding="utf-8").splitlines()
    except OSError:
        return edges
    for line in lines:
        if not line.strip() or line.lstrip().startswith("#") or ">" not in line:
            continue
        source, target = (part.strip() for part in line.split(">", 1))
        if source and target:
            edges.append((source, target))
    return edges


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


def _typing_prompt(sentence: str) -> str:
    """Add invisible characters so copying the displayed prompt carries them into the answer."""
    return ZERO_WIDTH_SPACE.join(sentence)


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
        self.combo_next: dict[str, list[str]] = {}
        self.combo_starters_by_first: dict[str, list[str]] = {}
        self.combo_starters: list[str] = []
        seen_combo_edges: set[tuple[str, str]] = set()
        seen_combo_starters: set[str] = set()
        for source, target in _load_combo_edges("word_combos.txt"):
            edge = (source, target)
            if (edge in seen_combo_edges or source not in self.words or target not in self.words
                    or not _can_follow(source, target)):
                continue
            # Never cache a move that strands its next player with a one-shot word.
            has_followup = any(
                candidate != target
                for first in _initial_variants(target[-1])
                for candidate in self.words_by_first.get(first, [])
            )
            if not has_followup:
                continue
            seen_combo_edges.add(edge)
            self.combo_next.setdefault(source, []).append(target)
            if source not in seen_combo_starters:
                seen_combo_starters.add(source)
                self.combo_starters.append(source)
                self.combo_starters_by_first.setdefault(source[0], []).append(source)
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
        starters = [word for word in self.words if any(
            self.words_by_first.get(first) for first in _initial_variants(word[-1])
        )]
        word = random.choice(starters or tuple(self.words))
        game: dict[str, object] = {
            "players": players, "all_players": list(players), "eliminated": set(), "winner": None,
            "bot_player": bot_player, "turn": 0,
            "used": {word}, "words": [word], "last": word,
            "turn_started": time.monotonic(), "turn_deadline": time.time() + 33,
            "remaining": {player: 30 for player in players},
            "view": view, "message": None,
        }
        self.word_games[view.channel_id] = game
        view.stop()
        if view.message:
            await view.message.edit(content="끝말잇기를 시작했어요!", view=None)
        game["message"] = await channel.send(embed=self._word_embed(game))
        game["status"] = f"시작 시간: <t:{int(time.time())}:R> · 3초 동안 주제어를 읽어 주세요."
        await self._refresh_word_embed(game)
        await asyncio.sleep(3)
        if self.word_games.get(view.channel_id) is not game:
            return
        game.pop("status", None)
        game["turn_started"] = time.monotonic()
        game["turn_deadline"] = time.time() + 30
        await self._refresh_word_embed(game)
        asyncio.create_task(self._expire_turn(channel, view.channel_id, game, 0, 30))

    def _word_embed(self, game: dict[str, object]) -> discord.Embed:
        players = game["players"]
        turn_index = int(game["turn"])
        current_player = players[turn_index]
        remaining = game["remaining"]
        rows = []
        eliminated = game.get("eliminated", set())
        winner = game.get("winner")
        for player in game.get("all_players", players):
            marker = "☠️ " if player in eliminated else ":tada: " if player == winner else ""
            if winner is not None:
                rows.append(f"{marker}<@{player}>")
            elif player == current_player:
                deadline = int(game["turn_deadline"])
                rows.append(f"{marker}<@{player}> 남은 시간: <t:{deadline}:R> <")
            elif player not in eliminated:
                rows.append(f"{marker}<@{player}> 남은 시간: {remaining[player]:.1f}초")
            else:
                rows.append(f"{marker}<@{player}>")
        words = game["words"]
        visible_words = words[-70:]
        lines: list[str] = []
        line_words: list[str] = []
        for item in visible_words:
            if item == "\n":
                if line_words:
                    lines.append(" → ".join(line_words))
                    line_words = []
            else:
                line_words.append(item)
        if line_words:
            lines.append(" → ".join(line_words))
        chain = "\n".join(lines)
        if len(words) > 70:
            chain = "… → " + chain
        status = str(game.get("status", ""))
        description = "\n".join(rows)
        if status:
            description += f"\n\n{status}"
        embed = discord.Embed(title="끝말잇기", description=description, color=self.bot.embed_color)
        embed.add_field(name="단어", value=chain[-1024:], inline=False)
        footer = ""
        if game.get("delete_failed"):
            footer = f"{footer} · " if footer else ""
            footer += "입력 메시지를 지우려면 봇에 메시지 관리 권한을 주세요."
        if footer:
            embed.set_footer(text=footer)
        return embed

    async def _refresh_word_embed(self, game: dict[str, object]) -> None:
        message = game.get("message")
        if message:
            await message.edit(embed=self._word_embed(game))

    def _available_followers(self, word: str, used: set[str]) -> list[str]:
        return [candidate for first in _initial_variants(word[-1])
                for candidate in self.words_by_first.get(first, [])
                if candidate not in used and candidate != word]

    async def _advance_word_turn(
        self, channel: discord.abc.Messageable, channel_id: int,
        game: dict[str, object], turn_token: int,
    ) -> bool:
        """Advance to a player with a legal move, eliminating players who have none."""
        players = game["players"]
        eliminated_this_turn: list[int] = []
        if not players:
            self.word_games.pop(channel_id, None)
            game["turn"] = 0
            await self._refresh_word_embed(game)
            return False

        game["turn"] %= len(players)
        while len(players) > 1:
            current = players[game["turn"]]
            if game.get("restart_chain"):
                has_move = any(
                    candidate not in game["used"] and len(candidate) >= 2
                    and self._available_followers(candidate, game["used"] | {candidate})
                    for candidate in self.words
                )
            else:
                has_move = bool(self._available_followers(str(game["last"]), game["used"]))
            if has_move:
                break
            players.pop(game["turn"])
            game.setdefault("eliminated", set()).add(current)
            eliminated_this_turn.append(current)
            game["words"].append("\n")
            game["restart_chain"] = True
            for player in players:
                game["remaining"][player] = min(30.0, float(game["remaining"][player]) + 5.0)
            game["turn"] %= len(players)

        if eliminated_this_turn and len(players) > 1:
            game["status"] = self._elimination_status(game, eliminated_this_turn, str(game["last"]))
            await self._refresh_word_embed(game)
            await asyncio.sleep(3)
            if self.word_games.get(channel_id) is not game:
                return False
            game.pop("status", None)

        if len(players) == 1:
            self.word_games.pop(channel_id, None)
            game["winner"] = players[0]
            game["turn"] = 0
            if eliminated_this_turn:
                game["status"] = self._elimination_status(game, eliminated_this_turn, str(game["last"]))
            await self._refresh_word_embed(game)
            return False

        current = players[game["turn"]]
        remaining = float(game["remaining"][current])
        game["turn_started"] = time.monotonic()
        game["turn_deadline"] = time.time() + remaining
        game["turn_token"] = turn_token
        asyncio.create_task(self._expire_turn(channel, channel_id, game, turn_token, remaining))
        await self._refresh_word_embed(game)
        if current == game.get("bot_player"):
            asyncio.create_task(self._play_bot_turn(channel, channel_id, game, turn_token, str(game["last"])))
        return True

    async def _expire_turn(
        self,
        channel: discord.abc.Messageable,
        channel_id: int,
        game: dict[str, object],
        turn_token: int,
        delay: float,
    ) -> None:
        await asyncio.sleep(max(0, delay))
        if self.word_games.get(channel_id) is not game or game.get("turn_token", 0) != turn_token:
            return
        players = game["players"]
        loser = players.pop(game["turn"])
        game.setdefault("eliminated", set()).add(loser)
        if len(players) <= 1:
            self.word_games.pop(channel_id, None)
            game["winner"] = players[0] if players else None
            game["turn"] = 0
            game["status"] = self._elimination_status(game, [loser], str(game["last"]))
            await self._refresh_word_embed(game)
            return
        # Reward every player still in the game when someone is eliminated.
        for player in players:
            game["remaining"][player] = min(30.0, float(game["remaining"][player]) + 5.0)
        # The next surviving player starts a fresh word chain.
        game["restart_chain"] = True
        game["words"].append("\n")
        game["turn"] %= len(players)
        game["status"] = "제한 시간 초과로 탈락했어요. 새 단어로 이어갑니다."
        game["status"] = self._elimination_status(game, [loser], str(game["last"]))
        await self._refresh_word_embed(game)
        await asyncio.sleep(3)
        if self.word_games.get(channel_id) is not game:
            return
        game.pop("status", None)
        await self._advance_word_turn(channel, channel_id, game, turn_token + 1)

    def _elimination_status(self, game: dict[str, object], eliminated: list[int], word: str) -> str:
        used = game["used"]
        options = [candidate for first in _initial_variants(word[-1])
                   for candidate in self.words_by_first.get(first, [])
                   if candidate != word and candidate not in used]
        options.sort()
        names = ", ".join(options[:12]) if options else "이어갈 수 있는 단어 없음"
        mention = " ".join(f"<@{user_id}> 탈락!" for user_id in eliminated)
        stamp = int(time.time())
        return f"{mention} · 이어갈 단어: {names} · 남은 시간: <t:{stamp}:R>"

    @commands.command(name="타자", aliases=["타자연습"])
    async def start_typing(self, ctx: commands.Context) -> None:
        if ctx.author.id in self.typing_games:
            await ctx.reply("타자 연습이 이미 진행 중이에요. 문장을 입력하거나 `ㅍ타자취소`로 취소하세요.", mention_author=False)
            return
        if not self.sentences:
            await ctx.reply("문장 자료를 읽지 못했어요.", mention_author=False)
            return
        sentence = random.choice(self.sentences)
        embed = discord.Embed(title="타자 연습", color=self.bot.embed_color)
        embed.add_field(name="제시 문장", value=f"> {_typing_prompt(sentence)}", inline=False)
        embed.add_field(name="입력한 문장", value="(입력 대기 중)", inline=False)
        embed.description = (
            "타수: \n"
            f"입력 길이: · 시작 시간: <t:{int(time.time())}:R>\n"
            "정확도: "
        )
        embed.set_author(name=ctx.author.display_name, icon_url=ctx.author.display_avatar.url)

        prompt_message = await ctx.send(embed=embed)
        self.typing_games[ctx.author.id] = {
            "channel": ctx.channel.id, "sentence": sentence,
            "started": time.monotonic(), "message": prompt_message,
        }
        try:
            await ctx.message.delete()
        except discord.HTTPException:
            pass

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
            if ZERO_WIDTH_SPACE in message.content:
                await message.channel.send("복붙이 감지됐어요. 문장을 직접 입력해 주세요.")
                return

            self.typing_games.pop(message.author.id, None)
            expected = str(typing["sentence"])
            elapsed = max(time.monotonic() - float(typing["started"]), 0.1)
            speed = _phoneme_count(message.content) / elapsed * 60
            accuracy = _accuracy(expected, message.content)
            embed = discord.Embed(title="타자 연습", color=self.bot.embed_color)
            embed.add_field(name="제시 문장", value=f"> {_typing_prompt(expected)}", inline=False)
            embed.add_field(name="입력한 문장", value=f"> {message.content or '(빈 문장)'}", inline=False)
            embed.description = (
                f"타수: **{speed:.0f}타/분**\n"
                f"입력 길이: **{len(message.content)}자** · 걸린 시간: **{elapsed:.2f}초**\n"
                f"정확도: **{accuracy:.2f}%**"
            )
            embed.set_author(name=message.author.display_name, icon_url=message.author.display_avatar.url)
            try:
                await message.delete()
            except discord.HTTPException:
                pass
            prompt_message = typing.get("message")
            if prompt_message:
                await prompt_message.edit(embed=embed)
            return

        game = self.word_games.get(message.channel.id)
        if not game or game.get("lobby") or message.content.startswith(str(self.bot.command_prefix)):
            return
        players = game["players"]
        current_id = players[game["turn"]]
        if message.author.id not in players:
            return
        try:
            await message.delete()
        except discord.Forbidden:
            game["delete_failed"] = True
        except discord.HTTPException:
            pass
        if message.author.id != current_id:
            return
        word = message.content.strip().lower()
        last = str(game["last"])
        used = game["used"]
        if word not in self.words:
            game["status"] = f"'{word}'은 없는 단어에요"
            await self._refresh_word_embed(game)
            return
        restarting = bool(game.get("restart_chain"))
        if len(word) < 2 or (not restarting and not _can_follow(last, word)):
            game["status"] = f"'{last[-1]}'(으)로 시작하는 단어를 입력해 주세요."
            await self._refresh_word_embed(game)
            return
        if word in used:
            game["status"] = "이미 사용한 단어예요. 다른 단어를 입력해 주세요."
            await self._refresh_word_embed(game)
            return
        dictionary_continuations = [candidate for first in _initial_variants(word[-1])
                                    for candidate in self.words_by_first.get(first, [])
                                    if candidate != word]
        continuations = [candidate for candidate in dictionary_continuations if candidate not in used]
        if not dictionary_continuations:
            game["status"] = f"'{word}'은 한방단어에요"
            await self._refresh_word_embed(game)
            return
        game.pop("status", None)
        elapsed = time.monotonic() - float(game["turn_started"])
        bonus = max(0.1, 3.0 - len(game["words"]) * 0.1)
        game["remaining"][current_id] = min(30.0, max(0.0, float(game["remaining"][current_id]) - elapsed) + bonus)
        used.add(word)
        game["words"].append(word)
        game["last"] = word
        game.pop("restart_chain", None)
        if not continuations:
            # The next player has no legal continuation and is eliminated.
            game["turn"] = (game["turn"] + 1) % len(players)
            game["status"] = "이어갈 단어가 없어 다음 차례가 탈락했어요. 새 단어로 이어갑니다."
            await self._advance_word_turn(
                message.channel, message.channel.id, game, int(game.get("turn_token", 0)) + 1,
            )
            return
        game["turn"] = (game["turn"] + 1) % len(players)
        await self._advance_word_turn(
            message.channel, message.channel.id, game, int(game.get("turn_token", 0)) + 1,
        )

    async def _play_bot_turn(
        self, channel: discord.abc.Messageable, channel_id: int,
        game: dict[str, object], turn_token: int, previous_word: str,
    ) -> None:
        await asyncio.sleep(random.uniform(0.6, 1.2))
        players = game["players"]
        if (self.word_games.get(channel_id) is not game
                or int(game.get("turn_token", 0)) != turn_token
                or players[game["turn"]] != game["bot_player"]):
            return
        bot_id = int(game["bot_player"])
        game["remaining"][bot_id] = max(
            0.0, float(game["remaining"][bot_id]) - (time.monotonic() - float(game["turn_started"])),
        )
        used = game["used"]
        restarting = bool(game.get("restart_chain"))
        candidates = [
            candidate for candidate in (self.words if restarting else [
                item for first in _initial_variants(previous_word[-1])
                for item in self.words_by_first.get(first, [])
            ])
            if candidate not in used
            and any(next_word not in used and next_word != candidate
                    for first in _initial_variants(candidate[-1])
                    for next_word in self.words_by_first.get(first, []))
        ]
        if not candidates:
            game["status"] = "이어갈 단어가 없어 봇이 탈락했어요. 새 단어로 이어갑니다."
            await self._advance_word_turn(channel, channel_id, game, turn_token + 1)
            return
        # Prefer a prepared reply to the exact word, then start a combo from
        # the matching initial-syllable bucket. The route file is indexed once
        # when the cog loads, so a turn never scans every combo line.
        candidate_set = set(candidates)
        prepared_move = next(
            (word for word in self.combo_next.get(previous_word, ()) if word in candidate_set),
            None,
        )
        if prepared_move is None:
            if restarting:
                openings = self.combo_starters
            else:
                openings = [
                    word
                    for first in _initial_variants(previous_word[-1])
                    for word in self.combo_starters_by_first.get(first, ())
                ]
            prepared_move = next(
                (word for word in openings if word not in used and word in candidate_set),
                None,
            )
        if prepared_move:
            reply = prepared_move
        else:
            reply = None
        if reply is None:
            # Sample a modest candidate pool and score only a modest reply sample;
            # this keeps the combo play responsive with the full dictionary loaded.
            shortlist = random.sample(candidates, min(48, len(candidates)))

            def combo_score(candidate: str) -> tuple[int, int, float]:
                replies = self._available_followers(candidate, used | {candidate})
                if not replies:
                    return (0, 0, random.random())
                sampled_replies = random.sample(replies, min(8, len(replies)))
                worst_escape = max(len(self._available_followers(opponent_word, used | {candidate, opponent_word}))
                                   for opponent_word in sampled_replies)
                # Prefer moves whose sampled opponent replies leave few bot escapes,
                # while retaining a legal follow-up for the bot itself.
                return (worst_escape, len(replies), random.random())

            reply = min(shortlist, key=combo_score)
        used.add(reply)
        game["words"].append(reply)
        game["last"] = reply
        game.pop("restart_chain", None)
        game["turn"] = (game["turn"] + 1) % len(players)
        await self._advance_word_turn(channel, channel_id, game, turn_token + 1)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Games(bot))
