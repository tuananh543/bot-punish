import os
import sqlite3
from datetime import datetime, timezone, timedelta

import discord
from discord import app_commands
from dotenv import load_dotenv

load_dotenv()

TOKEN = os.getenv("DISCORD_TOKEN")
ROLE_ID = int(os.getenv("ALLOWED_ROLE_ID", "0"))          # Role được phép dùng bot
CHANNEL_ID = int(os.getenv("DISCIPLINE_CHANNEL_ID", "0"))  # Kênh đăng thông báo (0 = kênh đang gõ lệnh)
LOG_CHANNEL_ID = int(os.getenv("LOG_CHANNEL_ID", "0"))                  # Kênh log tạo / cập nhật kỷ luật
DELETE_LOG_CHANNEL_ID = int(os.getenv("DELETE_LOG_CHANNEL_ID", "0"))    # Kênh log xóa kỷ luật
DB_PATH = os.getenv("DB_PATH", "kyluat.db")

VN_TZ = timezone(timedelta(hours=7))
STATUS_ACTIVE = "🟠 Đang chấp hành"
STATUS_DONE = "🟢 Đã hoàn thành"


# ---------------------------- DATABASE ----------------------------
db = sqlite3.connect(DB_PATH)
db.row_factory = sqlite3.Row
db.execute(
    """
    CREATE TABLE IF NOT EXISTS discipline (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id    INTEGER NOT NULL,
        channel_id  INTEGER NOT NULL,
        message_id  INTEGER NOT NULL UNIQUE,
        issuer_id   INTEGER NOT NULL,
        target_id   INTEGER NOT NULL,
        reason      TEXT    NOT NULL,
        created_at  INTEGER NOT NULL,
        expire_at   INTEGER NOT NULL,
        status      TEXT    NOT NULL DEFAULT 'active'
    )
    """
)
db.execute("CREATE INDEX IF NOT EXISTS idx_target ON discipline(guild_id, target_id)")
# Thêm cột hình phạt nếu database cũ chưa có
if "penalty" not in [r["name"] for r in db.execute("PRAGMA table_info(discipline)")]:
    db.execute("ALTER TABLE discipline ADD COLUMN penalty TEXT")
db.commit()


def db_add(guild_id, channel_id, message_id, issuer_id, target_id, reason, created_at, expire_at, penalty) -> int:
    cur = db.execute(
        "INSERT INTO discipline (guild_id, channel_id, message_id, issuer_id, target_id, reason, created_at, expire_at, penalty)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (guild_id, channel_id, message_id, issuer_id, target_id, reason, created_at, expire_at, penalty),
    )
    db.commit()
    return cur.lastrowid


def db_set_status(message_id: int, status: str):
    db.execute("UPDATE discipline SET status = ? WHERE message_id = ?", (status, message_id))
    db.commit()


def db_history(guild_id: int, target_id: int):
    return db.execute(
        "SELECT * FROM discipline WHERE guild_id = ? AND target_id = ? ORDER BY created_at DESC",
        (guild_id, target_id),
    ).fetchall()


def db_get(case_id: int, guild_id: int):
    return db.execute(
        "SELECT * FROM discipline WHERE id = ? AND guild_id = ?", (case_id, guild_id)
    ).fetchone()


def db_get_by_message(message_id: int):
    return db.execute("SELECT * FROM discipline WHERE message_id = ?", (message_id,)).fetchone()


def db_delete(case_id: int):
    db.execute("DELETE FROM discipline WHERE id = ?", (case_id,))
    db.commit()


def db_get_by_message(message_id: int):
    return db.execute("SELECT * FROM discipline WHERE message_id = ?", (message_id,)).fetchone()


# ---------------------------- QUYỀN ----------------------------
def has_allowed_role(member) -> bool:
    return isinstance(member, discord.Member) and any(r.id == ROLE_ID for r in member.roles)


# ---------------------------- LOG ----------------------------
async def send_log(guild: discord.Guild, channel_id: int, embed: discord.Embed):
    """Gửi embed vào kênh log. Không làm bot lỗi nếu kênh sai / thiếu quyền."""
    if not channel_id or guild is None:
        return
    try:
        channel = guild.get_channel(channel_id) or await guild.fetch_channel(channel_id)
        await channel.send(embed=embed)
    except (discord.NotFound, discord.Forbidden, discord.HTTPException) as e:
        print(f"[LOG] Không gửi được log vào kênh {channel_id}: {e}")


def case_log_embed(title: str, color: discord.Color, case, actor: discord.abc.User) -> discord.Embed:
    url = f"https://discord.com/channels/{case['guild_id']}/{case['channel_id']}/{case['message_id']}"
    status = "🟠 Đang chấp hành" if case["status"] == "active" else "🟢 Đã hoàn thành"
    embed = discord.Embed(title=title, color=color, timestamp=datetime.now(VN_TZ))
    embed.add_field(name="Mã kỷ luật", value=f"#{case['id']}", inline=True)
    embed.add_field(name="🚫 Người bị kỷ luật", value=f"<@{case['target_id']}>", inline=True)
    embed.add_field(name="👮 Người kỷ luật", value=f"<@{case['issuer_id']}>", inline=True)
    embed.add_field(name="📝 Lý do", value=case["reason"], inline=False)
    embed.add_field(name="⚖️ Hình phạt", value=case["penalty"] or "Không ghi", inline=False)
    embed.add_field(name="📅 Ngày kỷ luật", value=f"<t:{case['created_at']}:D>", inline=True)
    embed.add_field(name="⏳ Ngày hết hạn", value=f"<t:{case['expire_at']}:D>", inline=True)
    embed.add_field(name="📌 Tình trạng", value=status, inline=True)
    embed.add_field(name="🔗 Thông báo gốc", value=f"[Xem tin nhắn]({url})", inline=False)
    embed.set_footer(text=f"Thực hiện bởi {actor.display_name} ({actor.id})")
    return embed


# ---------------------------- NÚT BẤM ----------------------------
def build_view(status: str = "active") -> "StatusView":
    view = StatusView()
    view.btn_active.disabled = status == "active"
    view.btn_done.disabled = status == "done"
    return view


class StatusView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)  # view bền vững, vẫn hoạt động sau khi bot restart

    async def _update(self, interaction: discord.Interaction, status: str):
        if not has_allowed_role(interaction.user):
            await interaction.response.send_message(
                "❌ Bạn không có quyền sử dụng nút này.", ephemeral=True
            )
            return

        embed = interaction.message.embeds[0]
        if status == "active":
            text, color = STATUS_ACTIVE, discord.Color.orange()
        else:
            text, color = STATUS_DONE, discord.Color.green()

        for i, f in enumerate(embed.fields):
            if "Tình trạng" in f.name:
                embed.set_field_at(i, name="📌 Tình trạng", value=text, inline=False)
                break
        embed.color = color
        embed.set_footer(text=f"Cập nhật bởi {interaction.user.display_name}")
        embed.timestamp = datetime.now(VN_TZ)

        case = db_get_by_message(interaction.message.id)
        old_status = case["status"] if case else None
        db_set_status(interaction.message.id, status)
        await interaction.response.edit_message(embed=embed, view=build_view(status))

        if case is not None and old_status != status:
            case = db_get_by_message(interaction.message.id)
            if status == "done":
                title, color = f"🟢 Kỷ luật #{case['id']} đã hoàn thành", discord.Color.green()
            else:
                title, color = f"🟠 Kỷ luật #{case['id']} chuyển về đang chấp hành", discord.Color.orange()
            await send_log(interaction.guild, LOG_CHANNEL_ID, case_log_embed(title, color, case, interaction.user))

    @discord.ui.button(label="Đang chấp hành", style=discord.ButtonStyle.primary,
                       emoji="🟠", custom_id="kyluat:active")
    async def btn_active(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._update(interaction, "active")

    @discord.ui.button(label="Đã hoàn thành", style=discord.ButtonStyle.success,
                       emoji="🟢", custom_id="kyluat:done")
    async def btn_done(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._update(interaction, "done")


# ---------------------------- BOT ----------------------------
class DisciplineBot(discord.Client):
    def __init__(self):
        super().__init__(intents=discord.Intents.default())
        self.tree = app_commands.CommandTree(self)

    async def setup_hook(self):
        self.add_view(StatusView())
        await self.tree.sync()


bot = DisciplineBot()


@bot.tree.command(name="kyluat", description="Tạo thông báo kỷ luật")
@app_commands.describe(
    nguoi_bi_ky_luat="Người bị kỷ luật",
    ly_do="Lý do kỷ luật",
    hinh_phat="Hình phạt (VD: Mute 7 ngày, tước role...)",
    ngay_het_han="Ngày hết hạn kỷ luật (định dạng dd/mm/yyyy)",
)
async def kyluat(
    interaction: discord.Interaction,
    nguoi_bi_ky_luat: discord.Member,
    ly_do: str,
    hinh_phat: str,
    ngay_het_han: str,
):
    if not has_allowed_role(interaction.user):
        await interaction.response.send_message(
            "❌ Bạn không có quyền sử dụng bot này.", ephemeral=True
        )
        return

    try:
        expire = datetime.strptime(ngay_het_han.strip(), "%d/%m/%Y").replace(
            hour=23, minute=59, tzinfo=VN_TZ
        )
    except ValueError:
        await interaction.response.send_message(
            "❌ Ngày hết hạn sai định dạng. Hãy nhập dạng `dd/mm/yyyy`, ví dụ `25/12/2026`.",
            ephemeral=True,
        )
        return

    now = datetime.now(VN_TZ)
    if expire <= now:
        await interaction.response.send_message(
            "❌ Ngày hết hạn phải sau ngày hiện tại.", ephemeral=True
        )
        return

    embed = discord.Embed(
        title="⚠️ THÔNG BÁO KỶ LUẬT",
        color=discord.Color.orange(),
        timestamp=now,
    )
    embed.add_field(name="👮 Người kỷ luật", value=interaction.user.mention, inline=True)
    embed.add_field(name="🚫 Người bị kỷ luật", value=nguoi_bi_ky_luat.mention, inline=True)
    embed.add_field(name="📝 Lý do", value=ly_do, inline=False)
    embed.add_field(name="⚖️ Hình phạt", value=hinh_phat, inline=False)
    embed.add_field(name="📅 Ngày kỷ luật", value=f"<t:{int(now.timestamp())}:D>", inline=True)
    embed.add_field(name="⏳ Ngày hết hạn", value=f"<t:{int(expire.timestamp())}:D>", inline=True)
    embed.add_field(name="📌 Tình trạng", value=STATUS_ACTIVE, inline=False)
    embed.set_thumbnail(url=nguoi_bi_ky_luat.display_avatar.url)

    channel = bot.get_channel(CHANNEL_ID) if CHANNEL_ID else interaction.channel
    if channel is None:
        channel = interaction.channel

    msg = await channel.send(
        content=nguoi_bi_ky_luat.mention,
        embed=embed,
        view=build_view("active"),
    )
    case_id = db_add(
        interaction.guild_id, channel.id, msg.id, interaction.user.id,
        nguoi_bi_ky_luat.id, ly_do, int(now.timestamp()), int(expire.timestamp()), hinh_phat,
    )
    await interaction.response.send_message(
        f"✅ Đã gửi thông báo kỷ luật (mã #{case_id}): {msg.jump_url}", ephemeral=True
    )
    case = db_get(case_id, interaction.guild_id)
    await send_log(
        interaction.guild, LOG_CHANNEL_ID,
        case_log_embed(f"⚠️ Kỷ luật mới #{case_id}", discord.Color.orange(), case, interaction.user),
    )


@bot.tree.command(name="lichsu", description="Xem lịch sử kỷ luật của một thành viên")
@app_commands.describe(thanh_vien="Thành viên cần kiểm tra")
async def lichsu(interaction: discord.Interaction, thanh_vien: discord.Member):
    if not has_allowed_role(interaction.user):
        await interaction.response.send_message(
            "❌ Bạn không có quyền sử dụng bot này.", ephemeral=True
        )
        return

    rows = db_history(interaction.guild_id, thanh_vien.id)
    total = len(rows)
    active = sum(1 for r in rows if r["status"] == "active")
    done = total - active

    embed = discord.Embed(
        title=f"📋 Lịch sử kỷ luật: {thanh_vien.display_name}",
        color=discord.Color.red() if active else discord.Color.blurple(),
    )
    embed.set_thumbnail(url=thanh_vien.display_avatar.url)
    embed.add_field(name="Tổng số lần", value=str(total), inline=True)
    embed.add_field(name="🟠 Đang chấp hành", value=str(active), inline=True)
    embed.add_field(name="🟢 Đã hoàn thành", value=str(done), inline=True)

    if total == 0:
        embed.description = "✅ Thành viên này chưa từng bị kỷ luật."
    else:
        lines = []
        for r in rows[:10]:
            icon = "🟠" if r["status"] == "active" else "🟢"
            url = f"https://discord.com/channels/{r['guild_id']}/{r['channel_id']}/{r['message_id']}"
            reason = r["reason"] if len(r["reason"]) <= 60 else r["reason"][:57] + "..."
            penalty = r["penalty"] or "Không ghi"
            if len(penalty) > 40:
                penalty = penalty[:37] + "..."
            lines.append(
                f"{icon} **#{r['id']}** • <t:{r['created_at']}:d> → <t:{r['expire_at']}:d>\n"
                f"└ {reason}\n"
                f"└ ⚖️ {penalty} • [xem]({url})"
            )
        embed.add_field(
            name=f"Gần nhất ({min(total, 10)}/{total})",
            value="\n".join(lines),
            inline=False,
        )

    await interaction.response.send_message(embed=embed, ephemeral=True)


class ConfirmDeleteView(discord.ui.View):
    def __init__(self, case, user_id: int):
        super().__init__(timeout=60)
        self.case = case
        self.user_id = user_id

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ Đây không phải yêu cầu của bạn.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Xác nhận xóa", style=discord.ButtonStyle.danger, emoji="🗑️")
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        case = self.case
        db_delete(case["id"])

        # Xóa luôn thông báo gốc trong kênh (nếu còn)
        note = ""
        try:
            channel = interaction.guild.get_channel(case["channel_id"]) or await interaction.guild.fetch_channel(case["channel_id"])
            msg = await channel.fetch_message(case["message_id"])
            await msg.delete()
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            note = "\n⚠️ Không xóa được tin nhắn thông báo gốc (đã bị xóa hoặc bot thiếu quyền)."

        self.stop()
        await interaction.response.edit_message(
            content=f"✅ Đã xóa mã kỷ luật **#{case['id']}**.{note}", embed=None, view=None
        )
        await send_log(
            interaction.guild, DELETE_LOG_CHANNEL_ID,
            case_log_embed(f"🗑️ Đã xóa kỷ luật #{case['id']}", discord.Color.red(), case, interaction.user),
        )

    @discord.ui.button(label="Hủy", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.stop()
        await interaction.response.edit_message(content="Đã hủy, không xóa gì cả.", embed=None, view=None)


@bot.tree.command(name="xoakyluat", description="Xóa một mã kỷ luật")
@app_commands.describe(ma="Mã kỷ luật cần xóa (xem trong /lichsu hoặc lúc tạo kỷ luật)")
async def xoakyluat(interaction: discord.Interaction, ma: int):
    if not has_allowed_role(interaction.user):
        await interaction.response.send_message(
            "❌ Bạn không có quyền sử dụng bot này.", ephemeral=True
        )
        return

    case = db_get(ma, interaction.guild_id)
    if case is None:
        await interaction.response.send_message(
            f"❌ Không tìm thấy mã kỷ luật **#{ma}** trong server này.", ephemeral=True
        )
        return

    status = "🟠 Đang chấp hành" if case["status"] == "active" else "🟢 Đã hoàn thành"
    embed = discord.Embed(title=f"🗑️ Xóa mã kỷ luật #{case['id']}?", color=discord.Color.red())
    embed.add_field(name="Người bị kỷ luật", value=f"<@{case['target_id']}>", inline=True)
    embed.add_field(name="Người kỷ luật", value=f"<@{case['issuer_id']}>", inline=True)
    embed.add_field(name="Lý do", value=case["reason"], inline=False)
    embed.add_field(name="Hình phạt", value=case["penalty"] or "Không ghi", inline=False)
    embed.add_field(name="Ngày kỷ luật", value=f"<t:{case['created_at']}:D>", inline=True)
    embed.add_field(name="Tình trạng", value=status, inline=True)
    embed.set_footer(text="Hành động này không thể hoàn tác. Thông báo gốc cũng sẽ bị xóa.")

    await interaction.response.send_message(
        embed=embed, view=ConfirmDeleteView(case, interaction.user.id), ephemeral=True
    )


@bot.event
async def on_ready():
    print(f"Bot đã đăng nhập: {bot.user} (ID: {bot.user.id})")


bot.run(TOKEN)