import discord
from discord.ext import commands
from discord import app_commands
import json
import os
from datetime import datetime
import pytz
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from dotenv import load_dotenv

load_dotenv()

TOKEN    = os.getenv("DISCORD_TOKEN")
GUILD_ID = discord.Object(id=int(os.getenv("GUILD_ID")))
EST      = pytz.timezone("America/New_York")

# ── Persistent config ────────────────────────────────────────────────────────
CONFIG_FILE = "config.json"

def load_config() -> dict:
    if os.path.exists(CONFIG_FILE):
        with open(CONFIG_FILE, "r") as f:
            return json.load(f)
    return {}

def save_config(cfg: dict):
    with open(CONFIG_FILE, "w") as f:
        json.dump(cfg, f, indent=2)

config: dict = load_config()

# ── Log storage ──────────────────────────────────────────────────────────────
LOGS_FILE = "logs.json"

def load_logs() -> list:
    if os.path.exists(LOGS_FILE):
        with open(LOGS_FILE, "r") as f:
            return json.load(f)
    return []

def save_logs(logs: list):
    with open(LOGS_FILE, "w") as f:
        json.dump(logs, f, indent=2, default=str)

logs: list = load_logs()

# ── Bot setup ────────────────────────────────────────────────────────────────
intents = discord.Intents.default()
intents.voice_states    = True
intents.guilds          = True
intents.members         = True
intents.message_content = True

bot       = commands.Bot(command_prefix="!", intents=intents)
scheduler = AsyncIOScheduler(timezone=EST)

# ── Result colours & labels ──────────────────────────────────────────────────
RESULT_META = {
    0: {"label": "❌ Full Loss",    "color": 0xED4245},
    1: {"label": "⚠️ Partial Win", "color": 0xFEE75C},
    2: {"label": "✅ Full Win",     "color": 0x57F287},
}
PENDING_COLOR = 0x5865F2

# ── Build the snapshot embed ─────────────────────────────────────────────────
def build_embed(timestamp: str, channel_data: list, result: int | None, set_by: str | None) -> discord.Embed:
    if result is None:
        color       = PENDING_COLOR
        result_line = "⏳ *Awaiting result…*"
    else:
        meta        = RESULT_META[result]
        color       = meta["color"]
        result_line = f"{meta['label']}  ·  set by {set_by}"

    all_members  = []
    all_deafened = []
    for ch in channel_data:
        all_members.extend(ch["members"])
        all_deafened.extend(ch.get("deafened", []))

    member_block   = "```\n" + "\n".join(all_members)  + "\n```" if all_members  else "*Empty*"
    deafened_block = "```\n" + "\n".join(all_deafened) + "\n```" if all_deafened else "*None*"

    embed = discord.Embed(
        title="📋 Voice Snapshot",
        description=f"🕐 **{timestamp}**\n\n**Result:** {result_line}",
        color=color,
    )
    embed.add_field(
        name=f"🔊 Users ({len(all_members)})",
        value=member_block,
        inline=False,
    )
    embed.add_field(
        name=f"🔇 Deafened ({len(all_deafened)})",
        value=deafened_block,
        inline=False,
    )
    return embed

# ── Persistent result-button view ────────────────────────────────────────────
class ResultView(discord.ui.View):
    """Attached to every snapshot message. Buttons edit the message in-place."""

    def __init__(self, log_index: int, timestamp: str, channel_data: list):
        super().__init__(timeout=None)        # survive bot restarts
        self.log_index    = log_index
        self.timestamp    = timestamp
        self.channel_data = channel_data

    async def _apply(self, interaction: discord.Interaction, result: int):
        set_by = str(interaction.user)
        logs[self.log_index]["result"]        = result
        logs[self.log_index]["result_label"]  = RESULT_META[result]["label"]
        logs[self.log_index]["result_set_by"] = set_by
        save_logs(logs)

        embed = build_embed(self.timestamp, self.channel_data, result, set_by)

        # Disable all buttons once a result is chosen
        for child in self.children:
            child.disabled = True

        await interaction.response.edit_message(embed=embed, view=self)

    @discord.ui.button(label="❌ Full Loss",    style=discord.ButtonStyle.danger,   custom_id="result_0")
    async def full_loss(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._apply(interaction, 0)

    @discord.ui.button(label="⚠️ Partial Win", style=discord.ButtonStyle.secondary, custom_id="result_1")
    async def partial_win(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._apply(interaction, 1)

    @discord.ui.button(label="✅ Full Win",     style=discord.ButtonStyle.success,  custom_id="result_2")
    async def full_win(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._apply(interaction, 2)


# ── Core snapshot logic ───────────────────────────────────────────────────────
async def take_snapshot(guild: discord.Guild | None = None):
    now       = datetime.now(EST)
    timestamp = now.strftime("%Y-%m-%d %I:%M %p EST")
    targets   = [guild] if guild else bot.guilds

    for g in targets:
        gid = str(g.id)
        cfg = config.get(gid)
        if not cfg or not cfg.get("channels"):
            continue

        log_channel = g.get_channel(cfg["log_channel"])
        if log_channel is None:
            continue

        channel_data = []
        for ch_id in cfg["channels"]:
            ch = g.get_channel(ch_id)
            if ch is None:
                continue
            channel_data.append({
                "channel_id":   ch_id,
                "channel_name": ch.name,
                "members":      [m.display_name for m in ch.members if not m.voice.self_deaf and not m.voice.deaf],
                "deafened":     [m.display_name for m in ch.members if m.voice.self_deaf or m.voice.deaf],
            })

        entry = {
            "timestamp":     timestamp,
            "guild_id":      g.id,
            "guild_name":    g.name,
            "channels":      channel_data,
            "result":        None,
            "result_label":  None,
            "result_set_by": None,
        }
        logs.append(entry)
        log_index = len(logs) - 1
        save_logs(logs)

        embed = build_embed(timestamp, channel_data, result=None, set_by=None)
        view  = ResultView(log_index=log_index, timestamp=timestamp, channel_data=channel_data)
        await log_channel.send(embed=embed, view=view)


# ── Bot events ────────────────────────────────────────────────────────────────
@bot.event
async def on_ready():
    print(f"✅ Logged in as {bot.user} ({bot.user.id})")

    # Re-register the persistent view so buttons still work after a restart
    bot.add_view(ResultView(log_index=-1, timestamp="", channel_data=[]))

    times = [(10, 15), (13, 15), (16, 15), (19, 15), (22, 15)]
    for hour, minute in times:
        scheduler.add_job(
            take_snapshot,
            CronTrigger(hour=hour, minute=minute, timezone=EST),
            id=f"snapshot_{hour}_{minute}",
            replace_existing=True,
        )
    scheduler.start()
    print("⏰ Scheduler:", ", ".join(f"{h}:{m:02d} EST" for h, m in times))

    try:
        synced = await bot.tree.sync(guild=GUILD_ID)
        print(f"🔄 Synced {len(synced)} command(s) to guild.")
    except Exception as e:
        print(f"Sync error: {e}")


# ── /setup ────────────────────────────────────────────────────────────────────
@bot.tree.command(name="setup", description="Choose up to 2 voice channels to track and a log channel.")
@app_commands.describe(
    log_channel="Text channel where snapshots will be posted",
    channel1="First voice channel to track",
    channel2="(Optional) Second voice channel to track",
)
async def setup(
    interaction: discord.Interaction,
    log_channel: discord.TextChannel,
    channel1:    discord.VoiceChannel,
    channel2:    discord.VoiceChannel = None,
):
    gid     = str(interaction.guild_id)
    tracked = [channel1.id] + ([channel2.id] if channel2 else [])
    config[gid] = {"channels": tracked, "log_channel": log_channel.id}
    save_config(config)

    names = ", ".join(f"**{interaction.guild.get_channel(c).name}**" for c in tracked)
    await interaction.response.send_message(
        f"✅ Setup complete!\n"
        f"📡 Tracking: {names}\n"
        f"📝 Logging to: {log_channel.mention}\n\n"
        f"Snapshots at **10:15 AM · 1:15 PM · 4:15 PM · 7:15 PM · 10:15 PM EST** daily.",
        ephemeral=True,
    )


# ── /snapshot ─────────────────────────────────────────────────────────────────
@bot.tree.command(name="snapshot", description="Manually trigger a voice channel snapshot right now.")
async def manual_snapshot(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    await take_snapshot(guild=interaction.guild)
    await interaction.followup.send("📸 Snapshot posted!", ephemeral=True)


# ── /channels ─────────────────────────────────────────────────────────────────
@bot.tree.command(name="channels", description="View currently tracked voice channels.")
async def channels(interaction: discord.Interaction):
    gid = str(interaction.guild_id)
    cfg = config.get(gid)
    if not cfg or not cfg.get("channels"):
        await interaction.response.send_message("⚠️ No channels configured. Use `/setup` first.", ephemeral=True)
        return

    tracked  = [f"🔊 {interaction.guild.get_channel(c).name}" for c in cfg["channels"]]
    log_ch   = interaction.guild.get_channel(cfg.get("log_channel"))

    embed = discord.Embed(title="📡 Bot Configuration", color=PENDING_COLOR)
    embed.add_field(name="Tracked Channels",   value="\n".join(tracked),          inline=False)
    embed.add_field(name="Log Channel",        value=log_ch.mention if log_ch else "Not set", inline=False)
    embed.add_field(name="Snapshot Times (EST)", value="10:15 AM · 1:15 PM · 4:15 PM · 7:15 PM · 10:15 PM", inline=False)
    await interaction.response.send_message(embed=embed, ephemeral=True)


# ── /history ──────────────────────────────────────────────────────────────────
@bot.tree.command(name="history", description="View the last N snapshots with their results.")
@app_commands.describe(count="Number of entries to show (default 5, max 20)")
async def history(interaction: discord.Interaction, count: int = 5):
    count      = min(count, 20)
    guild_logs = [e for e in logs if e.get("guild_id") == interaction.guild_id]
    if not guild_logs:
        await interaction.response.send_message("⚠️ No snapshots for this server.", ephemeral=True)
        return

    recent = guild_logs[-count:][::-1]
    embed  = discord.Embed(title=f"📜 Last {len(recent)} Snapshots", color=PENDING_COLOR)
    for entry in recent:
        result     = entry.get("result_label") or "⏳ Pending"
        ch_summary = " | ".join(f"{c['channel_name']}: {len(c['members'])} users" for c in entry["channels"])
        embed.add_field(name=entry["timestamp"], value=f"Result: **{result}**\n{ch_summary}", inline=False)

    await interaction.response.send_message(embed=embed, ephemeral=True)


# ── Run ───────────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    bot.run(TOKEN)
