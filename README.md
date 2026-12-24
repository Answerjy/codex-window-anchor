# codex-window-anchor

**Your five-hour window reset two hours ago. You just found out. Now the next reset is two hours later than it had to be.**

`codex-window-anchor` fixes that. It watches your ChatGPT Plus / Codex five-hour window and, the moment a fresh window opens, sends one tiny request with the cheapest model to anchor it. The next reset starts counting immediately — not whenever you happen to sit back down.

> No limit bypass. No extra allowance. Just better timing inside the quota you already pay for.

## The problem

Plus plans have a five-hour window and a weekly window. The five-hour window doesn't start at reset — it starts at your **first allowance-consuming request after the reset**.

```text
02:00  window resets          <- nobody is awake
04:00  you start working      <- window finally starts
09:00  next reset             <- two hours later than necessary
```

With anchoring:

```text
02:00  window resets
02:01  tiny Luna ping anchors the window
07:01  next reset             <- a full two hours earlier
```

Over a day of heavy use, that drift compounds. Anchoring keeps your resets as early as they can possibly be.

## What it does

- **Reads quota, not guesses.** Uses the official Codex app-server protocol (`account/rateLimits/read`) to see the real used percentage and reset time. Read-only, consumes nothing.
- **Knows a fresh window when it sees one.** Pings only at 0% used with ≥4h59m left — the signature of an unanchored window. Already started working yourself? It stays out of the way.
- **Pings as cheaply as possible.** GPT-6 Luna, `low` reasoning, empty directory, read-only sandbox, ephemeral session, one-line prompt.
- **Verifies its own work.** 65 seconds after pinging, it re-reads quota and confirms the reset time actually anchored.
- **Sleeps like it means it.** Up to 15 minutes between checks, waking ~65 seconds after each reset. No minute-by-minute polling, no busy loop.
- **Respects your weekly limit.** If weekly remaining allowance hits 0%, it does not ping.
- **Fails quietly and safely.** Dry-run by default, duplicate-ping guard, single-instance lock, failure cooldown, stops after repeated failures, rotating logs.

## Quick start

Requirements: Python 3.10+, [Codex CLI](https://github.com/openai/codex) installed and logged in.

See what it would do, without calling any model:

```bash
python3 codex_window_anchor.py --once
```

```text
[2026-12-24 23:00:57] Starting window ping (dry-run; model=gpt-6-luna; effort=low; weekly_guard=zero-only)
[2026-12-24 23:00:57] skip active 5h window; 5h used=97% reset_in=10783s; weekly used=82% remaining=18%; next_check_in=900s
```

Run it for real:

```bash
python3 codex_window_anchor.py --enable-ping
```

Only anchor during your waking hours, say noon to 4 AM:

```bash
python3 codex_window_anchor.py --enable-ping --active-start 12 --active-end 4
```

| Flag | Default | Meaning |
|---|---|---|
| `--enable-ping` | off | Actually send the ping; otherwise dry-run |
| `--once` | off | Check once and exit (cron / Task Scheduler friendly) |
| `--model` | `gpt-6-luna` | Model used for the ping |
| `--effort` | `low` | Reasoning effort for the ping |
| `--active-start` | `0` | Active start hour (0–23, local time) |
| `--active-end` | `24` | Active end hour (1–24, local time) |

Background examples: [systemd service](examples/codex-window-anchor.service) · [crontab](examples/crontab.txt)

State and logs live next to the script: `state.json`, `window_ping.log`.

## FAQ

**Does this give me more quota?**
No. It cannot create allowance. It only starts each five-hour window at the earliest possible moment, so resets arrive earlier.

**What does a ping cost?**
The Codex CLI injects its agent prompt, so even a tiny ping is ~12k input tokens — about **0.03 credits** at GPT-6 Luna rates, roughly 0.15 credits/day anchored around the clock.

**If the window anchors and I don't use it, do I lose weekly allowance?**
No. Weekly allowance only decreases by actual consumption. An unused anchored window simply expires.

**What if I start working before it pings?**
It sees the window is already anchored and does nothing. No duplicate ping.

**What if my weekly allowance runs out?**
At exactly 0% weekly remaining, it stops pinging until the weekly reset.

**Is this affiliated with OpenAI?**
No. It's an unofficial community tool using the Codex CLI and its app-server protocol, which may change. Automated requests may be subject to provider terms — use responsibly, at your own risk.

## 中文说明

Plus 套餐的 5 小时窗口不是重置就开始计时，而是重置后你发出第一条消耗额度的请求才开始。你晚回来两小时，下一次重置就晚两小时，一天下来越漂越晚。

这个脚本通过官方 Codex app-server 只读查询额度，新窗口一开就用最便宜的 GPT-6 Luna low 发一条极小请求把窗口锚定，重置时间从最早一刻开始算。平时最多 15 分钟检查一次，接近重置才精确唤醒；周额度剩余为 0% 时不执行；默认 dry-run，不加 `--enable-ping` 绝不调用模型；ping 后还会验证是否真的锚定成功。

它**不绕过、不增加额度**，只是把窗口开始时间提前。一次 ping 约 0.03 credits，锚定后不用也不会额外扣周额度。

## License

MIT
