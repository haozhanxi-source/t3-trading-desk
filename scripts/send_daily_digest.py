#!/usr/bin/env python3
# ruff: noqa: E501
"""Daily post-close verification & concise email digest for T3 Trading Desk.

Runs `decision_loop.verify_decisions()` (unless `--skip-verify` is passed),
computes the OOS scorecard + active decision summary, and sends a clean
plain-text + HTML digest email via SMTP SSL (defaults to Gmail SMTP 465).

Credentials are loaded from environment variables or `~/.config/t3-trading-desk-mail.env`:
  SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASS, MAIL_TO
"""

from __future__ import annotations

import argparse
import html
import json
import os
import pathlib
import smtplib
import ssl
import sys
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from typing import Any

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts import decision_loop  # noqa: E402
from scripts import evolution_store as evo_store  # noqa: E402

CST = timezone(timedelta(hours=8))
DEFAULT_ENV_FILE = pathlib.Path.home() / ".config" / "t3-trading-desk-mail.env"


def _load_env_file(path: pathlib.Path) -> None:
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v


def _badge(status: str) -> str:
    return {"pass": "🟢 PASS", "warn": "🟡 WARN", "fail": "🔴 FAIL"}.get(status, status.upper())


def _fmt_num(val: Any, suffix: str = "", signed: bool = False) -> str:
    if val is None:
        return "—"
    try:
        num = float(val)
    except (TypeError, ValueError):
        return str(val)
    fmt = f"{num:+.2f}" if signed else f"{num:.2f}"
    return f"{fmt}{suffix}"


def build_digest_content(
    scorecard: dict[str, Any],
    active_decisions: list[dict[str, Any]],
    verify_result: dict[str, Any] | None = None,
    now_cst: datetime | None = None,
) -> tuple[str, str, str]:
    """Return (subject, plain_text, html_body)."""
    now = now_cst or datetime.now(CST)
    date_str = now.strftime("%Y-%m-%d")

    acc = scorecard.get("accountability_3d") or {}
    dims = acc.get("dimensions") or {}
    grade = acc.get("overall_grade") or "—"
    gen = scorecard.get("current_rule_generation") or "gen-0"
    pending_count = int(scorecard.get("pending_review_count") or 0)
    pending_queue = scorecard.get("pending_review_queue") or []
    open_proposals = int(scorecard.get("open_evolution_proposals_count") or 0)
    drift = scorecard.get("regime_drift_warning") or {}
    by_type = scorecard.get("by_type") or {}
    trade_m = scorecard.get("trade_metrics") or {}
    no_trade_m = scorecard.get("no_trade_metrics") or {}

    subject = (
        f"[T3投研日报 {date_str}] 评级 {grade} ({gen})"
        f" · 待复盘 {pending_count}"
        f" · 活跃 {len(active_decisions)}"
    )
    if drift.get("active"):
        subject += f" · ⚠️漂移{str(drift.get('severity', '')).upper()}"

    loss_d = dims.get("loss") or {}
    idle_d = dims.get("idle_opportunity") or {}
    cap_d = dims.get("under_capture") or {}

    # ---------- Plain text ----------
    lines: list[str] = [
        f"T3 中低频投研 · 前瞻决策日报 ({date_str} {now.strftime('%H:%M')} CST)",
        f"样本外起点: {scorecard.get('oos_start_date', '2026-12-02')} | 规则世代: {gen} | 综合评级: {grade}",
        f"累计决策: {scorecard.get('total_decisions', 0)} (TRADE {by_type.get('TRADE', 0)} / NO_TRADE {by_type.get('NO_TRADE', 0)} / WATCH {by_type.get('WATCH', 0)})",
        "",
        "【一、三维战绩问责】",
        f"- 亏钱/重复踩坑: {_badge(loss_d.get('status', 'pass'))} | 累计 {_fmt_num(loss_d.get('cumulative_r'), 'R', signed=True)} | 重复犯错 {loss_d.get('repeated_same_mistake_count', 0)} 次",
        f"  {loss_d.get('diagnosis', '')}",
        f"- 踏空/空转效率: {_badge(idle_d.get('status', 'pass'))} | 踏空机会成本 {_fmt_num(idle_d.get('opportunity_cost_r'), 'R')} | 错失大行情 {idle_d.get('missed_big_move_count', 0)} 次",
        f"  {idle_d.get('diagnosis', '')}",
        f"- 赚少了/捕获率: {_badge(cap_d.get('status', 'warn'))} | 平均捕获率 {_fmt_num(cap_d.get('avg_capture_pct'), '%')} (门槛 45%)",
        f"  {cap_d.get('diagnosis', '')}",
        "",
        "【二、进化驱动与漂移预警】",
        f"- 市场漂移预警: {'⚠️ 触发 (' + str(drift.get('severity')) + ') ' if drift.get('active') else '正常 — '}{drift.get('summary', '')}",
        f"- 待审批进化提案: {open_proposals} 条",
    ]

    if verify_result is not None:
        auto_props = verify_result.get("auto_generated_proposals") or []
        lines.append(
            f"- 今日盘后核验: 检查 {verify_result.get('checked', 0)} 笔"
            f" | 新增检查点 {verify_result.get('checkpoints_written', 0)}"
            f" | 触发新提案 {len(auto_props)} 条"
            f" | 错误 {len(verify_result.get('errors') or [])} 条"
        )

    lines.append("")
    lines.append(f"【三、待复盘队列 ({pending_count})】")
    if pending_queue:
        for item in pending_queue[:10]:
            lines.append(
                f"- {item.get('decision_id')} | {item.get('symbol')} ({item.get('decision_type')}/{item.get('direction')})"
                f" | 原因: {item.get('pending_reason') or item.get('counterfactual_verdict') or '到期/触发'}"
                f" | 现价收益: {_fmt_num(item.get('live_return_pct'), '%', signed=True)}"
            )
    else:
        lines.append("- 暂无待复盘欠账。")

    lines.append("")
    lines.append(f"【四、当前活跃追踪 ({len(active_decisions)})】")
    if active_decisions:
        for d in active_decisions[:12]:
            snap = d.get("frozen_snapshot") or {}
            plan_parts = []
            if d.get("planned_entry") is not None:
                plan_parts.append(f"入场 {d['planned_entry']}")
            if d.get("planned_stop") is not None:
                plan_parts.append(f"止损 {d['planned_stop']}")
            if d.get("planned_target") is not None:
                plan_parts.append(f"目标 {d['planned_target']}")
            plan_str = " / ".join(plan_parts) if plan_parts else "无参考价位"
            reason = str(d.get("reason_summary") or snap.get("reason_summary") or "")[:60]
            lines.append(
                f"- {d.get('symbol')} [{d.get('decision_type')}/{d.get('direction')}]"
                f" ({plan_str}) | 状态: {d.get('status')} | {reason}"
            )
    else:
        lines.append("- 当前无活跃追踪决策。")

    lines.extend(
        [
            "",
            f"交易胜率: {_fmt_num(trade_m.get('win_rate_pct'), '%')} | 期望R: {_fmt_num(trade_m.get('avg_r'), 'R', signed=True)}"
            f" | 不交易避坑率: {_fmt_num(no_trade_m.get('restraint_accuracy_pct'), '%')}",
            "注：本邮件由 t3-decision-verify.timer 自动发送，打开工作台「进化 → 前瞻决策账本」即可复盘与审批提案。",
        ]
    )
    plain_text = "\n".join(lines)

    # ---------- HTML ----------
    def _esc(val: Any) -> str:
        return html.escape(str(val if val is not None else ""))

    def _pill_style(status: str) -> str:
        if status == "fail":
            return "background:#fee2e2;color:#991b1b;border:1px solid #fca5a5;"
        if status == "warn":
            return "background:#fef3c7;color:#92400e;border:1px solid #fcd34d;"
        return "background:#dcfce7;color:#166534;border:1px solid #86efac;"

    pending_rows = ""
    if pending_queue:
        for item in pending_queue[:10]:
            pending_rows += (
                "<tr>"
                f"<td style='padding:6px 8px;border-bottom:1px solid #e5e7eb;font-family:monospace;'>{_esc(item.get('symbol'))}</td>"
                f"<td style='padding:6px 8px;border-bottom:1px solid #e5e7eb;'>{_esc(item.get('decision_type'))} / {_esc(item.get('direction'))}</td>"
                f"<td style='padding:6px 8px;border-bottom:1px solid #e5e7eb;'>{_esc(item.get('pending_reason') or item.get('counterfactual_verdict') or '到期/触发')}</td>"
                f"<td style='padding:6px 8px;border-bottom:1px solid #e5e7eb;text-align:right;'>{_esc(_fmt_num(item.get('live_return_pct'), '%', signed=True))}</td>"
                "</tr>"
            )
    else:
        pending_rows = "<tr><td colspan='4' style='padding:8px;color:#6b7280;'>暂无待复盘欠账。</td></tr>"

    active_rows = ""
    if active_decisions:
        for d in active_decisions[:12]:
            plan_str = " / ".join(
                p
                for p in [
                    f"入 {d['planned_entry']}" if d.get("planned_entry") is not None else "",
                    f"损 {d['planned_stop']}" if d.get("planned_stop") is not None else "",
                    f"标 {d['planned_target']}" if d.get("planned_target") is not None else "",
                ]
                if p
            ) or "—"
            reason = str(d.get("reason_summary") or "")[:70]
            active_rows += (
                "<tr>"
                f"<td style='padding:6px 8px;border-bottom:1px solid #e5e7eb;font-weight:600;'>{_esc(d.get('symbol'))}</td>"
                f"<td style='padding:6px 8px;border-bottom:1px solid #e5e7eb;'>{_esc(d.get('decision_type'))} / {_esc(d.get('direction'))}</td>"
                f"<td style='padding:6px 8px;border-bottom:1px solid #e5e7eb;font-family:monospace;font-size:12px;'>{_esc(plan_str)}</td>"
                f"<td style='padding:6px 8px;border-bottom:1px solid #e5e7eb;color:#374151;font-size:12px;'>{_esc(reason)}</td>"
                "</tr>"
            )
    else:
        active_rows = "<tr><td colspan='4' style='padding:8px;color:#6b7280;'>当前无活跃追踪决策。</td></tr>"

    verify_line = ""
    if verify_result is not None:
        verify_line = (
            f"<p style='margin:6px 0 0;font-size:13px;color:#4b5563;'>"
            f"今日核验：检查 <b>{verify_result.get('checked', 0)}</b> 笔 · "
            f"新检查点 <b>{verify_result.get('checkpoints_written', 0)}</b> · "
            f"新提案 <b>{len(verify_result.get('auto_generated_proposals') or [])}</b> · "
            f"错误 <b>{len(verify_result.get('errors') or [])}</b></p>"
        )

    html_body = f"""<!doctype html>
<html lang="zh-CN">
<body style="margin:0;padding:16px;background:#f9fafb;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;color:#111827;">
  <div style="max-width:680px;margin:0 auto;background:#ffffff;border:1px solid #e5e7eb;border-radius:10px;padding:20px;">
    <div style="border-bottom:1px solid #e5e7eb;padding-bottom:12px;margin-bottom:16px;">
      <div style="font-size:18px;font-weight:700;">T3 中低频投研 · 前瞻决策日报</div>
      <div style="font-size:13px;color:#6b7280;margin-top:4px;">
        {_esc(date_str)} {_esc(now.strftime('%H:%M'))} CST · 样本外起点 {_esc(scorecard.get('oos_start_date', '2026-12-02'))} · 规则世代 <b>{_esc(gen)}</b> · 综合评级 <b>{_esc(grade)}</b>
      </div>
      {verify_line}
    </div>

    <div style="font-size:14px;font-weight:700;margin:0 0 8px;">一、三维战绩问责</div>
    <table style="width:100%;border-collapse:collapse;font-size:13px;margin-bottom:16px;">
      <tr>
        <td style="padding:8px;border:1px solid #e5e7eb;width:33%;vertical-align:top;">
          <div style="font-weight:600;margin-bottom:4px;">亏钱 / 重复踩坑</div>
          <span style="display:inline-block;padding:2px 6px;border-radius:4px;font-size:11px;font-weight:600;{_pill_style(loss_d.get('status', 'pass'))}">{_esc(str(loss_d.get('status', 'pass')).upper())}</span>
          <div style="margin-top:6px;font-size:12px;color:#374151;">累计 {_esc(_fmt_num(loss_d.get('cumulative_r'), 'R', signed=True))} · 重复错 {loss_d.get('repeated_same_mistake_count', 0)} 次</div>
          <div style="margin-top:4px;font-size:12px;color:#6b7280;">{_esc(loss_d.get('diagnosis', ''))}</div>
        </td>
        <td style="padding:8px;border:1px solid #e5e7eb;width:33%;vertical-align:top;">
          <div style="font-weight:600;margin-bottom:4px;">踏空 / 空转效率</div>
          <span style="display:inline-block;padding:2px 6px;border-radius:4px;font-size:11px;font-weight:600;{_pill_style(idle_d.get('status', 'pass'))}">{_esc(str(idle_d.get('status', 'pass')).upper())}</span>
          <div style="margin-top:6px;font-size:12px;color:#374151;">机会成本 {_esc(_fmt_num(idle_d.get('opportunity_cost_r'), 'R'))} · 踏空 {idle_d.get('missed_big_move_count', 0)} 次</div>
          <div style="margin-top:4px;font-size:12px;color:#6b7280;">{_esc(idle_d.get('diagnosis', ''))}</div>
        </td>
        <td style="padding:8px;border:1px solid #e5e7eb;width:33%;vertical-align:top;">
          <div style="font-weight:600;margin-bottom:4px;">赚少了 / 捕获率</div>
          <span style="display:inline-block;padding:2px 6px;border-radius:4px;font-size:11px;font-weight:600;{_pill_style(cap_d.get('status', 'warn'))}">{_esc(str(cap_d.get('status', 'warn')).upper())}</span>
          <div style="margin-top:6px;font-size:12px;color:#374151;">平均捕获 {_esc(_fmt_num(cap_d.get('avg_capture_pct'), '%'))} (门槛 45%)</div>
          <div style="margin-top:4px;font-size:12px;color:#6b7280;">{_esc(cap_d.get('diagnosis', ''))}</div>
        </td>
      </tr>
    </table>

    <div style="background:#f3f4f6;border-radius:6px;padding:10px 12px;font-size:13px;margin-bottom:16px;">
      <b>漂移预警：</b>{'⚠️ ' + _esc(drift.get('severity')) + ' — ' if drift.get('active') else ''}{_esc(drift.get('summary', ''))}
      &nbsp;|&nbsp; <b>待审批进化提案：</b>{open_proposals} 条
    </div>

    <div style="font-size:14px;font-weight:700;margin:0 0 8px;">二、待复盘队列（{pending_count}）</div>
    <table style="width:100%;border-collapse:collapse;font-size:13px;margin-bottom:16px;">
      <thead>
        <tr style="background:#f9fafb;text-align:left;color:#6b7280;font-size:12px;">
          <th style="padding:6px 8px;border-bottom:1px solid #e5e7eb;">标的</th>
          <th style="padding:6px 8px;border-bottom:1px solid #e5e7eb;">决策</th>
          <th style="padding:6px 8px;border-bottom:1px solid #e5e7eb;">触发/到期原因</th>
          <th style="padding:6px 8px;border-bottom:1px solid #e5e7eb;text-align:right;">现价收益</th>
        </tr>
      </thead>
      <tbody>{pending_rows}</tbody>
    </table>

    <div style="font-size:14px;font-weight:700;margin:0 0 8px;">三、当前活跃追踪（{len(active_decisions)}）</div>
    <table style="width:100%;border-collapse:collapse;font-size:13px;margin-bottom:14px;">
      <thead>
        <tr style="background:#f9fafb;text-align:left;color:#6b7280;font-size:12px;">
          <th style="padding:6px 8px;border-bottom:1px solid #e5e7eb;">标的</th>
          <th style="padding:6px 8px;border-bottom:1px solid #e5e7eb;">决策</th>
          <th style="padding:6px 8px;border-bottom:1px solid #e5e7eb;">参考价位</th>
          <th style="padding:6px 8px;border-bottom:1px solid #e5e7eb;">逻辑摘要</th>
        </tr>
      </thead>
      <tbody>{active_rows}</tbody>
    </table>

    <div style="font-size:12px;color:#6b7280;border-top:1px solid #e5e7eb;padding-top:10px;">
      总计 {scorecard.get('total_decisions', 0)} 笔（TRADE {by_type.get('TRADE', 0)} / NO_TRADE {by_type.get('NO_TRADE', 0)} / WATCH {by_type.get('WATCH', 0)}）· 交易胜率 {_esc(_fmt_num(trade_m.get('win_rate_pct'), '%'))} · 期望R {_esc(_fmt_num(trade_m.get('avg_r'), 'R', signed=True))} · 避坑率 {_esc(_fmt_num(no_trade_m.get('restraint_accuracy_pct'), '%'))}
    </div>
  </div>
</body>
</html>"""

    return subject, plain_text, html_body


def send_email(subject: str, plain_text: str, html_body: str) -> dict[str, Any]:
    host = os.environ.get("SMTP_HOST", "smtp.gmail.com").strip()
    port = int(os.environ.get("SMTP_PORT", "465").strip())
    user = os.environ.get("SMTP_USER", "").strip()
    password = os.environ.get("SMTP_PASS", "").strip()
    mail_to = os.environ.get("MAIL_TO", user).strip()

    if not user or not password or not mail_to:
        raise RuntimeError("Missing SMTP_USER / SMTP_PASS / MAIL_TO configuration")

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = f"T3 Trading Desk <{user}>"
    msg["To"] = mail_to
    msg.set_content(plain_text)
    msg.add_alternative(html_body, subtype="html")

    ctx = ssl.create_default_context()
    with smtplib.SMTP_SSL(host, port, context=ctx, timeout=20) as srv:
        srv.login(user, password)
        srv.send_message(msg)

    return {"sent": True, "to": mail_to, "subject": subject}


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify forward decisions and email daily digest.")
    parser.add_argument("--skip-verify", action="store_true", help="Skip verify_decisions before building digest.")
    parser.add_argument("--dry-run", action="store_true", help="Print digest without sending email.")
    parser.add_argument("--env-file", default=str(DEFAULT_ENV_FILE), help="Path to SMTP env file.")
    parser.add_argument("--db-path", default=None, help="Optional evolution.db path override.")
    args = parser.parse_args()

    _load_env_file(pathlib.Path(args.env_file))

    verify_result: dict[str, Any] | None = None
    if not args.skip_verify:
        verify_result = decision_loop.verify_decisions(db_path=args.db_path)

    scorecard = decision_loop.compute_decision_scorecard(db_path=args.db_path, oos_only=True)
    store = evo_store.get_evolution_store(args.db_path)
    all_recent = store.list_decisions(limit=100)
    active_decisions = [
        d for d in all_recent if str(d.get("status") or "") in {"open", "tracking", "verified"}
    ]

    subject, plain_text, html_body = build_digest_content(
        scorecard=scorecard,
        active_decisions=active_decisions,
        verify_result=verify_result,
    )

    if args.dry_run:
        print(f"SUBJECT: {subject}\n")
        print(plain_text)
        return 0

    result = send_email(subject, plain_text, html_body)
    print(
        json.dumps(
            {
                "ok": True,
                "verify_checked": (verify_result or {}).get("checked"),
                "email": result,
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
