"""도움말 / 핑."""

from __future__ import annotations

import discord
from discord.ext import commands


class General(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @commands.command(name="도움", aliases=["help"])
    async def help(self, ctx: commands.Context):
        p = self.bot.command_prefix
        embed = discord.Embed(
            title="🍞 FrenchToast 명령어",
            description=f"명령어 앞에 `{p}`를 붙여 사용하세요.",
            color=self.bot.embed_color,
        )
        embed.add_field(
            name="🎞️ 움짤",
            value=f"`{p}움짤 [캡션]`\n이미지·URL·커스텀 이모지를 첨부하거나 이미지에 답장하세요.",
            inline=False,
        )
        embed.add_field(
            name="👋 입장·퇴장 · 서버 관리 권한",
            value=(
                f"설정: `{p}입장설정 #채널 [메시지]` · `{p}퇴장설정 #채널 [메시지]`\n"
                f"끄기: `{p}입장끄기` · `{p}퇴장끄기`\n"
                f"테스트·확인: `{p}입장테스트` · `{p}퇴장테스트` · `{p}설정확인`\n"
                "메시지 변수: `{user}` `{name}` `{username}` `{server}` `{count}`"
            ),
            inline=False,
        )
        embed.add_field(
            name="⏱️ 타임아웃 · 멤버 타임아웃 권한",
            value=(
                f"설정: `{p}타임아웃 @유저 <시간> [사유]` (별칭 `{p}탐아`)\n"
                f"해제: `{p}타임아웃해제 @유저` (별칭 `{p}탐아해제`)\n"
                "시간 예: `30초`, `10분`, `2시간`, `1시간30분` (최대 28일)\n"
                "시각 예: `15:30까지`, `오후 3시까지` (한국시간, 종료 후 자동 해제)"
            ),
            inline=False,
        )
        embed.add_field(
            name="📝 메시지 로그 · 서버 관리 권한",
            value=f"`{p}로그설정 #채널` · `{p}로그끄기`\n메시지 작성·수정·삭제를 기록합니다.",
            inline=False,
        )
        embed.add_field(
            name="⌨️ 한/영 변환",
            value=(
                f"`{p}안드로어 dkssud` → 안녕 · `{p}역안드로어 안녕` → dkssud\n"
                f"짧은 명령: `{p}안`, `{p}역안` · 답장하며 입력하면 해당 메시지를 변환합니다."
            ),
            inline=False,
        )
        embed.add_field(
            name="🎭 역할 메뉴 · 역할 관리 권한",
            value=f"`{p}역할메뉴 [단일|다중] @역할... [제목]`\n드롭다운으로 역할을 고르는 메시지를 만듭니다.",
            inline=False,
        )
        embed.add_field(
            name="🔎 기본 명령어",
            value=(
                f"`{p}끝말잇기` — 버튼으로 참가자를 모아 끝말잇기\n"
                f"`{p}타자` — 문장 타자 연습 (`{p}타자취소`로 취소)\n"
                f"`{p}핑` — 응답 시간 확인\n`{p}도움` — 이 도움말 보기"
            ),
            inline=False,
        )
        if self.bot.user:
            embed.set_thumbnail(url=self.bot.user.display_avatar.url)
        await ctx.reply(embed=embed, mention_author=False)

    @commands.command(name="핑", aliases=["ping"])
    async def ping(self, ctx: commands.Context):
        await ctx.reply(f"🏓 퐁! `{self.bot.latency * 1000:.0f}ms`", mention_author=False)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(General(bot))
