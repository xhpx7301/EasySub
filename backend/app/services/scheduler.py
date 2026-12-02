"""订阅到期、提醒、自动续费及维护任务。"""
from datetime import date, datetime, time, timedelta, timezone
from functools import wraps
from threading import RLock
from types import SimpleNamespace
from urllib.parse import quote

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app import activity, database
from app.billing import add_cycle
from app.config import settings
from app.models import Category, NotificationLog, PaymentMethod, Subscription, SystemSetting, User
from app.services import exchange, notify

_scheduler: BackgroundScheduler | None = None
_reminder_scan_time: str | None = None
_REMINDER_SCAN_TIME_KEY = "reminder_scan_time"
_scan_lock = RLock()


def _serialized(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        with _scan_lock:
            return fn(*args, **kwargs)
    return wrapped


def _parse_days(raw: str) -> list[int]:
    out = []
    for part in (raw or "").split(","):
        part = part.strip()
        if part.isdigit():
            out.append(int(part))
    return out


def normalize_reminder_scan_time(value: str) -> str:
    """验证 HH:MM 格式并规范化为零填充形式。"""
    try:
        return datetime.strptime(value, "%H:%M").strftime("%H:%M")
    except (TypeError, ValueError) as e:
        raise ValueError("提醒扫描时间必须为 HH:MM 格式") from e


def reminder_scan_time() -> str:
    """返回当前生效的扫描时间；环境变量只作为首次运行的默认值。"""
    if _reminder_scan_time:
        return _reminder_scan_time
    try:
        return normalize_reminder_scan_time(settings.reminder_scan_time)
    except ValueError:
        return "09:00"


def _scan_time() -> time:
    hour, minute = (int(x) for x in reminder_scan_time().split(":"))
    return time(hour=hour, minute=minute)


def _load_reminder_scan_time() -> str:
    """从系统设置恢复扫描时间；数据库不可用时回退到环境变量。"""
    if database.SessionLocal is not None:
        db = database.SessionLocal()
        try:
            row = db.get(SystemSetting, _REMINDER_SCAN_TIME_KEY)
            if row:
                return normalize_reminder_scan_time(row.value)
        except Exception:  # noqa: BLE001
            pass
        finally:
            db.close()
    return reminder_scan_time()


def reschedule_reminder_scans(value: str) -> str:
    """立即让已运行的每日和小时提醒任务使用新的扫描时间。"""
    global _reminder_scan_time
    normalized = normalize_reminder_scan_time(value)
    _reminder_scan_time = normalized
    if _scheduler is not None:
        hour, minute = (int(part) for part in normalized.split(":"))
        _scheduler.reschedule_job(
            "daily_due_tasks", trigger=CronTrigger(hour=hour, minute=minute)
        )
        _scheduler.reschedule_job(
            "hourly_reminder_scan", trigger=CronTrigger(minute=minute)
        )
    return normalized


def _reminder_rules(sub: Subscription) -> list[dict]:
    """规范化新版规则；旧版逗号字段继续按“到期前 N 天”解释。"""
    raw = sub.reminder_rules
    if isinstance(raw, list):
        rules = []
        for index, item in enumerate(raw):
            if not isinstance(item, dict):
                continue
            timing = item.get("timing")
            unit = item.get("unit")
            if timing not in {"before", "due", "after"} or unit not in {"day", "hour"}:
                continue
            try:
                value = max(1, int(item.get("value", 1)))
            except (TypeError, ValueError):
                value = 1
            if timing == "due":
                value, unit = 0, "day"
            rule_id = str(item.get("id") or f"rule-{index}")[:48]
            rules.append({
                "id": rule_id,
                "enabled": bool(item.get("enabled", True)),
                "timing": timing,
                "value": value,
                "unit": unit,
            })
        return rules

    rules = []
    for days in _parse_days(sub.remind_days_before):
        rules.append({
            "id": f"legacy-{days}",
            "enabled": True,
            "timing": "due" if days == 0 else "before",
            "value": 0 if days == 0 else days,
            "unit": "day",
        })
    return rules


def _rule_label(rule: dict) -> str:
    if rule["timing"] == "due":
        return "到期当天"
    unit = "天" if rule["unit"] == "day" else "小时"
    if rule["timing"] == "before":
        return f"到期前 {rule['value']} {unit}"
    return f"到期后 {rule['value']} {unit}"


def _row_on_day(row: NotificationLog, target_day: date) -> bool:
    if not row.sent_at:
        return False
    dt = row.sent_at
    if dt.tzinfo is None:
        return dt.date() == target_day or dt.replace(tzinfo=timezone.utc).astimezone().date() == target_day
    return dt.astimezone().date() == target_day


def _send_event(
    db,
    sub: Subscription,
    user: User,
    days_before: int,
    subject: str,
    body: str,
    text_md: str | None = None,
    event_key: str | None = None,
    rule_label: str | None = None,
    on_day: date | None = None,
    check_legacy: bool = False,
    retry_only: bool = False,
    text_wecom_md: str | None = None,
) -> tuple[int, int]:
    """按渠道记录通知结果，仅发送尚未成功的渠道；失败渠道按指数退避重试，绝不重复发送已成功渠道。"""
    now_utc = datetime.now(timezone.utc)
    today = on_day or date.today()

    if event_key:
        rows = list(
            db.scalars(
                select(NotificationLog).where(
                    NotificationLog.subscription_id == sub.id,
                    NotificationLog.event_key == event_key,
                )
            ).all()
        )
        if check_legacy:
            legacy_rows = [
                r
                for r in db.scalars(
                    select(NotificationLog).where(
                        NotificationLog.subscription_id == sub.id,
                        NotificationLog.days_before == days_before,
                        NotificationLog.event_key.is_(None),
                    )
                ).all()
                if _row_on_day(r, today)
            ]
            rows.extend(legacy_rows)
    else:
        rows = [
            r
            for r in db.scalars(
                select(NotificationLog).where(
                    NotificationLog.subscription_id == sub.id,
                    NotificationLog.days_before == days_before,
                )
            ).all()
            if _row_on_day(r, today)
        ]

    if retry_only and not rows:
        return 0, 0

    enabled = {ch for ch, conf in notify.load_config(user).items() if conf.get("enabled")}
    pending: set[str] = set()
    for channel in enabled:
        history = [r for r in rows if r.channel == channel or (r.channel or "").startswith("multi:")]
        if any(r.status == "sent" for r in history):
            continue
        failures = [r for r in history if r.status == "failed" and r.sent_at]
        if failures:
            last = max(r.sent_at for r in failures)
            last_utc = last.replace(tzinfo=timezone.utc) if last.tzinfo is None else last.astimezone(timezone.utc)
            backoff = min(3600, 60 * (2 ** (len(failures) - 1)))
            if len(failures) >= 5 or (now_utc - last_utc).total_seconds() < backoff:
                continue
        pending.add(channel)

    if not pending:
        return 0, 0

    results = notify.dispatch(
        user, subject, body, text_md=text_md, only_channels=pending, text_wecom_md=text_wecom_md
    )
    ok_ch: list[str] = []
    err_list: list[str] = []
    sent_ts = now_utc.replace(tzinfo=None)
    for result in results:
        ok = bool(result.get("ok"))
        ch = result["channel"]
        if ok:
            ok_ch.append(ch)
        else:
            err_list.append(f"{ch}: {result.get('error') or '发送失败'}")
        db.add(
            NotificationLog(
                subscription_id=sub.id,
                user_id=user.id,
                days_before=days_before,
                event_key=event_key,
                rule_label=rule_label,
                channel=ch,
                status="sent" if ok else "failed",
                message=(text_md or body) if ok else (result.get("error") or "通知发送失败，将按渠道重试"),
                sent_at=sent_ts,
            )
        )
    db.commit()

    if ok_ch:
        label_part = f"{rule_label}，" if rule_label else ""
        activity.log(
            "notify.reminder",
            f"已提醒「{sub.name}」（{label_part}渠道：{', '.join(ok_ch)}）",
            user=user,
        )
    if err_list:
        activity.log(
            "notify.reminder",
            f"提醒「{sub.name}」部分渠道失败：{'; '.join(err_list)}",
            user=user,
            level="error" if not ok_ch else "warn",
        )
    return int(bool(ok_ch)), int(bool(err_list))


def _rule_event(sub: Subscription, rule: dict, now: datetime) -> tuple[str, bool]:
    """返回 (事件唯一键, 当前扫描是否应发送)。"""
    due = sub.next_renewal_date
    if not due:
        return "", False
    prefix = f"renewal:{due.isoformat()}:{rule['id']}"
    timing, unit, value = rule["timing"], rule["unit"], rule["value"]
    days_left = (due - now.date()).days

    if timing == "due":
        return prefix, unit == "day" and days_left == 0
    if timing == "before" and unit == "day":
        return prefix, days_left == value
    if timing == "after" and unit == "day":
        days_after = -days_left
        return prefix, days_after == value

    due_at = datetime.combine(due, _scan_time())
    if timing == "before":
        seconds_left = (due_at - now).total_seconds()
        return prefix, 0 < seconds_left <= value * 3600
    seconds_after = (now - due_at).total_seconds()
    return prefix, seconds_after >= value * 3600


@_serialized
def run_auto_renewals(today: date | None = None) -> dict:
    """推进已开启自动续费的到期订阅。

    EasySub 无法替用户向服务商或支付平台扣费；这里的“自动续费”表示在
    预期自动扣款日到达后，自动维护本地的下次续费日期。若服务在到期日停机，
    恢复后会按原账期连续推进，避免把已经自动续费的项目长期显示为过期。
    """
    if database.SessionLocal is None:
        return {"renewed": 0, "skipped": "数据库未配置"}

    today = today or date.today()
    renewed: dict[int, tuple[SimpleNamespace, list[notify.AutoRenewalChange]]] = {}
    db = database.SessionLocal()
    try:
        subs = db.scalars(
            select(Subscription).options(selectinload(Subscription.category)).where(
                Subscription.is_active.is_(True),
                Subscription.auto_renew.is_(True),
                Subscription.billing_type == "recurring",
                Subscription.next_renewal_date.is_not(None),
                Subscription.next_renewal_date <= today,
            ).order_by(Subscription.user_id, Subscription.id)
        ).all()
        for sub in subs:
            old_due = sub.next_renewal_date
            anchor = sub.billing_anchor_day or (old_due.day if sub.cycle in ("month", "year") else None)
            if sub.cycle in ("month", "year") and sub.billing_anchor_day is None:
                sub.billing_anchor_day = anchor
            next_due = old_due
            # 按原到期日推进，保留月初、月末锚定日；同时补偿停机期间错过的多个周期。
            for _ in range(100_000):
                next_due = add_cycle(next_due, sub.cycle, sub.cycle_count, anchor_day=anchor)
                if next_due > today:
                    break
            else:
                raise RuntimeError(f"自动续费日期推进超出安全上限：订阅 {sub.id}")

            sub.next_renewal_date = next_due
            if sub.user_id not in renewed:
                user = db.get(User, sub.user_id)
                if user is None:
                    continue
                # 每位用户只读取一次通知配置，提交并关闭会话后再发送。
                renewed[user.id] = (SimpleNamespace(
                    id=user.id, username=user.username,
                    notify_config=notify.load_config(user),
                    notify_settings=dict(user.notify_settings or {}),
                ), [])
            category = sub.category
            if category is not None and not (category.is_system or category.user_id == sub.user_id):
                category = None
            renewed[sub.user_id][1].append(notify.AutoRenewalChange(
                name=sub.name, old_due=old_due, next_due=next_due,
                category_id=category.id if category else None,
                category_name=category.name if category else "未分类",
            ))
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()

    # 自动续费是账期记录更新，不伪造实际付款日期；单独写活动日志以便审计。
    for user, changes in renewed.values():
        for change in changes:
            activity.log(
                "subscription.auto_renew",
                f"自动续费记录「{change.name}」：下次续费 {change.old_due} -> {change.next_due}",
                user=user,
            )
        results = notify.dispatch_auto_renewal_summary(user, today, changes)
        failed = [r for r in results if not r.get("ok")]
        if failed:
            activity.log(
                "notify.renewal",
                "自动续费通知发送失败：" + "; ".join(
                    f"{r['channel']} 第 {r['part']} 条：{r['error']}" for r in failed
                ),
                user=user, level="warn",
            )
    return {"renewed": sum(len(changes) for _, changes in renewed.values())}


@_serialized
def run_reminder_scan(
    unit: str = "day", now: datetime | None = None, retry_only: bool = False
) -> dict:
    """扫描指定单位的提醒规则。天规则每天执行，小时规则每小时执行。"""
    if unit not in {"day", "hour"}:
        raise ValueError(f"未知提醒单位：{unit}")
    now = now or datetime.now()
    today = now.date()
    sent, failed = 0, 0
    if database.SessionLocal is None:
        return {"sent": 0, "failed": 0, "skipped": "数据库未配置"}
    db = database.SessionLocal()
    try:
        subs = db.scalars(
            select(Subscription).where(
                Subscription.is_active.is_(True),
                Subscription.billing_type == "recurring",
                Subscription.next_renewal_date.is_not(None),
            )
        ).all()
        for sub in subs:
            user = db.get(User, sub.user_id)
            if not user:
                continue
            # 只要启用了任意一个通知渠道即发送
            cfg = notify.load_config(user)
            if not any(cfg.get(c, {}).get("enabled") for c in notify.CHANNELS):
                continue
            days_left = (sub.next_renewal_date - today).days
            # 免打扰时段：非紧急（>=2 天）提醒暂缓，紧急（今天/明天）仍照常发；
            # 暂缓的提醒不写已发记录，次日扫描会再次评估。
            if days_left >= 2 and notify.in_quiet_hours(user):
                continue
            for rule in _reminder_rules(sub):
                if not rule["enabled"] or rule["unit"] != unit:
                    continue
                # 自动续费会在当天提醒之后顺延账期，逾期提醒仅适用于手动续费项目。
                if rule["timing"] == "after" and sub.auto_renew:
                    continue
                event_key, should_send = _rule_event(sub, rule, now)
                if not should_send:
                    continue
                label = _rule_label(rule)
                text_md, text_wecom_md = _build_reminder_texts(db, sub, user, days_left, reminder_label=label)
                subject = f"续费提醒：{sub.name}"
                days_code = rule["value"] if rule["timing"] == "before" and unit == "day" else 0
                ok, err = _send_event(
                    db,
                    sub,
                    user,
                    days_code,
                    subject,
                    notify._strip_md(text_md),
                    text_md=text_md,
                    event_key=event_key,
                    rule_label=label,
                    on_day=today,
                    check_legacy=(unit == "day" and rule["timing"] in {"before", "due"}),
                    retry_only=retry_only,
                    text_wecom_md=text_wecom_md,
                )
                sent += ok
                failed += err
        db.commit()
    finally:
        db.close()
    return {"sent": sent, "failed": failed}


@_serialized
def run_due_tasks() -> dict:
    """串行执行每日到期处理，让当天提醒在自动续费顺延前发出。"""
    return {
        "reminders": run_reminder_scan(),
        "hourly_reminders": run_reminder_scan(unit="hour"),
        "auto_renewals": run_auto_renewals(),
        "date_reminders": run_date_reminders(),
    }


def run_hourly_reminder_scan() -> dict:
    """每小时执行小时规则；每日主任务所在小时交由主任务处理，避免并发。"""
    now = datetime.now()
    if now.hour == _scan_time().hour:
        return {"sent": 0, "failed": 0, "skipped": "由每日任务处理"}
    return run_reminder_scan(unit="hour", now=now)


@_serialized
def run_date_reminders(retry_only: bool = False) -> dict:
    """试用期结束 / 取消截止 / 付款卡到期 提醒（每日检查）。

    用 NotificationLog.days_before 的哨兵值区分类型并去重：-1 试用、-2 取消、-3 卡到期。
    """
    if database.SessionLocal is None:
        return {"sent": 0, "skipped": "数据库未配置"}
    today = date.today()
    sent = 0
    db = database.SessionLocal()
    try:
        subs = db.scalars(select(Subscription).where(Subscription.is_active.is_(True))).all()
        for sub in subs:
            user = db.get(User, sub.user_id)
            if not user:
                continue
            cfg = notify.load_config(user)
            if not any(cfg.get(c, {}).get("enabled") for c in notify.CHANNELS):
                continue
            events = []  # (code, subject, text)
            if sub.trial_end:
                d = (sub.trial_end - today).days
                if d in (3, 1, 0):
                    when = "今天" if d == 0 else f"还有 {d} 天"
                    events.append((-1, f"试用将结束：{sub.name}",
                                   f"「{sub.name}」的免费试用{when}结束（{sub.trial_end}）。"
                                   f"如不想被自动扣费，请及时取消或确认转正。"))
            if sub.cancel_by:
                d = (sub.cancel_by - today).days
                if d in (3, 1, 0):
                    when = "今天" if d == 0 else f"还有 {d} 天"
                    events.append((-2, f"取消截止：{sub.name}",
                                   f"「{sub.name}」的取消截止日{when}到（{sub.cancel_by}）。"
                                   f"若要取消请在此之前操作。"))
            if sub.card_expiry:
                exp = _card_expiring(sub.card_expiry, today)
                if exp:
                    tail = f"（尾号 {sub.card_last4}）" if sub.card_last4 else ""
                    events.append((-3, f"付款卡将到期：{sub.name}",
                                   f"「{sub.name}」绑定的付款卡{tail}将于 {sub.card_expiry} 到期，"
                                   f"请及时更换，避免自动续费失败。"))
            for code, subject, body in events:
                ok, _ = _send_event(
                    db, sub, user, code, subject, body, on_day=today, retry_only=retry_only
                )
                sent += ok
        db.commit()
    finally:
        db.close()
    return {"sent": sent}


def retry_failed_notifications() -> dict:
    """定时仅重试失败的通知渠道，成功过的渠道不会重复发送。"""
    return {
        "day": run_reminder_scan(unit="day", retry_only=True),
        "hour": run_reminder_scan(unit="hour", retry_only=True),
        "date": run_date_reminders(retry_only=True),
    }


def _card_expiring(mmyy: str, today: date) -> bool:
    """卡有效期 MM/YY，若在本月或下月到期则返回 True。"""
    try:
        mm, yy = mmyy.replace(" ", "").split("/")
        m, y = int(mm), 2000 + int(yy) if len(yy) == 2 else int(yy)
        exp_last = date(y + (1 if m == 12 else 0), 1 if m == 12 else m + 1, 1)
        # 到期月的月末 = 下月1号前一天
        from datetime import timedelta
        exp_last = exp_last - timedelta(days=1)
        days = (exp_last - today).days
        return 0 <= days <= 45
    except Exception:  # noqa: BLE001
        return False


def run_weekly_digest() -> dict:
    """每周汇总：把即将续费/已过期的订阅汇总成一条消息推送（按用户设置的星期几）。"""
    if database.SessionLocal is None:
        return {"sent": 0, "skipped": "数据库未配置"}
    today = date.today()
    weekday = today.weekday()  # 0=周一
    sent = 0
    db = database.SessionLocal()
    try:
        users = db.scalars(select(User).where(User.is_active.is_(True))).all()
        for user in users:
            st = user.notify_settings or {}
            if not st.get("digest_enabled"):
                continue
            if int(st.get("digest_weekday", 0)) != weekday:
                continue
            cfg = notify.load_config(user)
            if not any(cfg.get(c, {}).get("enabled") for c in notify.CHANNELS):
                continue
            subs = db.scalars(select(Subscription).where(
                Subscription.user_id == user.id,
                Subscription.is_active.is_(True),
                Subscription.billing_type == "recurring",
                Subscription.next_renewal_date.is_not(None),
            )).all()
            upcoming = sorted(
                [s for s in subs if 0 <= (s.next_renewal_date - today).days <= 30],
                key=lambda s: s.next_renewal_date,
            )
            overdue = [s for s in subs if (s.next_renewal_date - today).days < 0]
            if not upcoming and not overdue:
                continue
            text_md = _build_digest_text(overdue, upcoming, today)
            notify.dispatch(
                user, "本周订阅汇总", notify._strip_md(text_md), text_md=text_md, event="digest",
                text_wecom_md=_build_digest_text(overdue, upcoming, today, wecom=True),
            )
            sent += 1
    finally:
        db.close()
    return {"sent": sent}


def _build_digest_text(
    overdue: list[Subscription], upcoming: list[Subscription], today: date, *, wecom: bool = False,
) -> str:
    mark = "**" if wecom else "*"
    escape = notify.escape_wecom_markdown if wecom else _escape_md
    lines = [f"📅 {mark}本周订阅汇总{mark}", ""]
    if overdue:
        lines.append(f"⚠️ 已过期 {len(overdue)} 项：")
        for sub in overdue[:10]:
            lines.append(f"· {escape(sub.name)}（{sub.next_renewal_date}）")
        lines.append("")
    if upcoming:
        lines.append(f"🔔 未来 30 天将续费 {len(upcoming)} 项：")
        for sub in upcoming[:15]:
            days_left = (sub.next_renewal_date - today).days
            lines.append(
                f"· {escape(sub.name)} — {sub.next_renewal_date}"
                f"（{days_left} 天，{sub.amount:.2f} {sub.currency}）"
            )
    return "\n".join(lines)


_CYCLE_CN = {"day": "天", "week": "周", "month": "月", "year": "年"}


def _escape_md(text: str) -> str:
    """转义 Markdown 中可能破坏排版的下划线/星号，保证名称等原样显示。"""
    if not text:
        return ""
    for ch in ("_", "*", "`", "["):
        text = text.replace(ch, "\\" + ch)
    return text


def _build_reminder_texts(
    db, sub: Subscription, user: User, days_left: int, reminder_label: str | None = None
) -> tuple[str, str]:
    """共用续费数据，生成适合 Telegram 和企业微信的 Markdown。"""
    amount = f"{sub.amount:.2f} {sub.currency}"
    in_base = exchange.convert(db, sub.amount, sub.currency, user.base_currency)
    base_str = ""
    if abs(in_base - sub.amount) > 1e-6 or sub.currency != user.base_currency:
        base_str = f"（≈ {in_base:.2f} {user.base_currency}）"

    # 关联信息
    cat = db.get(Category, sub.category_id) if sub.category_id else None
    pm = db.get(PaymentMethod, sub.payment_method_id) if sub.payment_method_id else None
    cycle_label = _CYCLE_CN.get(sub.cycle, sub.cycle)
    if (sub.cycle_count or 1) > 1:
        unit = "个月" if sub.cycle == "month" else cycle_label
        cycle_label = f"{sub.cycle_count} {unit}"

    if days_left < 0:
        ending = "👉 该项目仍未续费，请尽快处理，恢复服务或避免账号失效。"
    elif days_left == 0:
        ending = "👉 别忘了今天处理一下，保号 / 续费就万无一失～"
    else:
        ending = "👉 早点安排续费，省心又安心，避免到期失效～"

    def render(*, wecom: bool = False) -> str:
        mark = "**" if wecom else "*"
        escape = notify.escape_wecom_markdown if wecom else _escape_md
        if days_left < 0:
            when = f"⚠️ {mark}已逾期 {-days_left} 天{mark}"
            summary = f"已逾期 {-days_left} 天"
        elif days_left == 0:
            when = f"⚠️ {mark}今天到期{mark}"
            summary = "今天就到期啦"
        else:
            when = f"还有 {mark}{days_left}{mark} 天"
            summary = f"还有 {days_left} 天到期"
        lines = [f"🔔 {mark}续费提醒{mark}｜{summary}", ""]

        title = escape(sub.name)
        if sub.plan:
            title += f"（{escape(sub.plan)}）"
        if wecom:
            title = " ".join(title.splitlines())
        lines.append(f"📦 项目：{mark}{title}{mark}")
        if cat:
            lines.append(f"🗂️ 分类：{escape(cat.name)}")
        lines.append(f"📅 到期：{mark}{sub.next_renewal_date}{mark}（{when}）")
        if reminder_label:
            lines.append(f"⏰ 规则：{reminder_label}")
        lines.append(f"💰 金额：{mark}{amount}{mark}{base_str} / {cycle_label}")
        if pm:
            lines.append(f"💳 付款：{escape(pm.name)}")
        lines.append(f"🔁 自动续费：{'已启用' if sub.auto_renew else '未启用'}")
        if sub.family_members:
            lines.append(f"👨‍👩‍👧 家庭成员：{escape('、'.join(sub.family_members))}")
        if sub.remark:
            lines.append(f"📝 备注：{escape(sub.remark)}")
        if sub.url:
            website = sub.url
            if wecom:
                if website.lower().startswith(("https://", "http://")):
                    target = quote(website, safe=":/?#[]@!$&'*+,;=-._~%")
                    website = f"[打开官网]({target})"
                else:
                    website = escape(website)
            lines.append(f"🔗 官网：{website}")
        return "\n".join([*lines, "", ending])

    return render(), render(wecom=True)


def start_scheduler() -> None:
    global _scheduler, _reminder_scan_time
    if _scheduler is not None:
        return
    _reminder_scan_time = _load_reminder_scan_time()
    hour, minute = (int(x) for x in _reminder_scan_time.split(":"))

    # 启动恢复仅补齐昨天及更早的遗漏，保留今天的账期给每日任务先提醒后顺延。
    try:
        run_auto_renewals(today=date.today() - timedelta(days=1))
    except Exception as e:  # noqa: BLE001
        print(f"[scheduler] 自动续费补偿扫描失败：{type(e).__name__}: {e}")

    _scheduler = BackgroundScheduler(timezone=settings.tz)
    _scheduler.add_job(
        run_due_tasks,
        CronTrigger(hour=hour, minute=minute),
        id="daily_due_tasks",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    # 小时规则在每小时的同一分钟扫描；每日主任务所在小时由 run_due_tasks 串行处理。
    _scheduler.add_job(
        run_hourly_reminder_scan,
        CronTrigger(minute=minute),
        id="hourly_reminder_scan",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    # 每天凌晨 4 点刷新汇率
    _scheduler.add_job(
        _refresh_rates_job,
        CronTrigger(hour=4, minute=0),
        id="daily_rate_refresh",
        replace_existing=True,
    )
    # 每天凌晨 3:30 自动整站备份到本地磁盘
    _scheduler.add_job(
        _auto_backup_job,
        CronTrigger(hour=3, minute=30),
        id="daily_auto_backup",
        replace_existing=True,
    )
    # 每天 08:00 检查是否到用户设定的每周汇总日
    _scheduler.add_job(
        run_weekly_digest,
        CronTrigger(hour=8, minute=0),
        id="weekly_digest",
        replace_existing=True,
    )
    # 每 5 分钟检查并仅重试失败的通知渠道（带指数退避）
    _scheduler.add_job(
        retry_failed_notifications,
        "interval",
        minutes=5,
        id="retry_failed",
        replace_existing=True,
        max_instances=1,
    )
    _scheduler.start()


def _auto_backup_job() -> None:
    from app.services import autobackup  # 延迟导入避免循环依赖
    try:
        autobackup.run_auto_backup()
    except Exception:  # noqa: BLE001
        pass


def _refresh_rates_job() -> None:
    if database.SessionLocal is None:
        return
    db = database.SessionLocal()
    try:
        exchange.refresh_rates(db)
    except Exception:  # noqa: BLE001
        pass
    finally:
        db.close()


def shutdown_scheduler() -> None:
    global _scheduler
    if _scheduler:
        _scheduler.shutdown(wait=False)
        _scheduler = None
