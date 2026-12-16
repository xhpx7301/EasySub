"""统一多渠道通知服务。

在 Telegram 之外新增：飞书 Bot / QQ Bot / Bark / Email / Pushplus / Webhook。
每个用户的渠道配置保存在 users.notify_config（JSON）中；Telegram 为兼容旧版，
未写入 notify_config 时回退读取旧的 telegram_* 列。

对外主要接口：
- default_config()            返回全部渠道的默认结构
- load_config(user)           读取某用户完整配置（含旧列回退）
- apply_config(user, cfg)     把配置写回 user（并同步 telegram 旧列以兼容）
- dispatch(user, subject, text_plain, text_md=None)  向所有已启用渠道推送
- send_one(channel, conf, subject, text)             按单渠道配置发送（用于测试）
"""
import base64
import copy
import hashlib
import hmac
import json
import re
import smtplib
import ssl
import time
import urllib.parse
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import date
from email.message import EmailMessage

import httpx

from app import crypto, outbound
from app.services import telegram

_WECOM_TEXT_LIMIT = 2048
_WECOM_APP_MARKDOWN_LIMIT = 2048
_WECOM_ROBOT_MARKDOWN_LIMIT = 4096
_WECOM_CARD_DESCRIPTION_LIMIT = 512
_DISCORD_CONTENT_LIMIT = 1900

# 各渠道需加密存储的敏感字段
_SECRET_FIELDS = {
    "telegram": ["bot_token"], "feishu": ["app_secret"], "qq": ["app_secret"],
    "email": ["password"], "pushplus": ["token"], "serverchan": ["sendkey"],
    "wecom": ["secret"],
    "dingtalk": ["secret"], "ntfy": ["token"], "gotify": ["token"], "webhook": ["secret"],
}

# ---- 渠道默认配置 ---------------------------------------------------------- #
_DEFAULTS = {
    "telegram": {"enabled": False, "bot_token": "", "chat_id": "", "admin_id": "",
                 "api_base": "", "proxy": "", "disable_web_page_preview": False},
    "feishu": {"enabled": False, "app_id": "", "app_secret": "", "chat_ids": ""},
    "qq": {"enabled": False, "app_id": "", "app_secret": "", "group_ids": "", "user_ids": ""},
    "bark": {"enabled": False, "urls": [], "group": "", "level": "active", "icon": ""},
    "email": {"enabled": False, "host": "", "port": 465, "ssl": True, "username": "",
              "password": "", "from": "", "to": ""},
    "pushplus": {"enabled": False, "token": "", "topic": "", "channel": "wechat"},
    "serverchan": {"enabled": False, "sendkey": ""},
    # 企业微信：mode=webhook 群机器人；mode=app 自建应用（企业ID+应用ID+Secret，可走 API 代理）
    "wecom": {"enabled": False, "mode": "webhook", "url": "",
              "corp_id": "", "agent_id": "", "secret": "", "proxy_base": "",
              "to_user": "@all", "to_party": "", "to_tag": "",
              "msg_type": "text", "card_url": ""},
    "dingtalk": {"enabled": False, "url": "", "secret": ""},
    "discord": {"enabled": False, "url": ""},
    "slack": {"enabled": False, "url": ""},
    "ntfy": {"enabled": False, "server": "https://ntfy.sh", "topic": "", "token": ""},
    "gotify": {"enabled": False, "server": "", "token": "", "priority": 5},
    "webhook": {"enabled": False, "urls": [], "secret": "", "headers": [], "template": "",
                "timeout_ms": 5000, "max_retries": 3},
}

CHANNELS = list(_DEFAULTS.keys())


def default_config() -> dict:
    return copy.deepcopy(_DEFAULTS)


def load_config(user) -> dict:
    cfg = default_config()
    saved = user.notify_config or {}
    for key, sub in saved.items():
        if key in cfg and isinstance(sub, dict):
            cfg[key].update({k: v for k, v in sub.items() if k in cfg[key]})
    # 解密敏感字段（历史明文原样返回）
    for ch, fields in _SECRET_FIELDS.items():
        for f in fields:
            if cfg.get(ch, {}).get(f):
                cfg[ch][f] = crypto.decrypt(cfg[ch][f])
    # 兼容旧版：telegram 尚未存入 notify_config 时用旧列回填
    if not (isinstance(saved, dict) and saved.get("telegram")):
        cfg["telegram"].update({
            "enabled": bool(getattr(user, "telegram_enabled", False)),
            "bot_token": getattr(user, "telegram_bot_token", "") or "",
            "chat_id": getattr(user, "telegram_chat_id", "") or "",
            "admin_id": getattr(user, "telegram_admin_id", "") or "",
            "api_base": getattr(user, "telegram_api_base", "") or "",
            "proxy": getattr(user, "telegram_proxy", "") or "",
        })
    return cfg


def apply_config(user, incoming: dict) -> dict:
    """把前端提交的配置合并进默认结构后写回 user.notify_config，返回规范化后的配置。"""
    cfg = default_config()
    for key, sub in (incoming or {}).items():
        if key in cfg and isinstance(sub, dict):
            cfg[key].update({k: v for k, v in sub.items() if k in cfg[key]})
    # 同步 telegram 到旧列（保持明文，验证机器人/测试等旧路径直接可用）
    tg = cfg["telegram"]
    user.telegram_enabled = bool(tg.get("enabled"))
    user.telegram_bot_token = tg.get("bot_token") or None
    user.telegram_chat_id = tg.get("chat_id") or None
    user.telegram_admin_id = tg.get("admin_id") or None
    user.telegram_api_base = tg.get("api_base") or None
    user.telegram_proxy = tg.get("proxy") or None
    # 敏感字段加密后再写入 notify_config
    stored = copy.deepcopy(cfg)
    for ch, fields in _SECRET_FIELDS.items():
        for f in fields:
            if stored.get(ch, {}).get(f):
                stored[ch][f] = crypto.encrypt(stored[ch][f])
    user.notify_config = stored
    return cfg


# ---- 文本处理 -------------------------------------------------------------- #
def _strip_md(text: str) -> str:
    """去掉 Markdown 强调符号，供不支持 Markdown 的渠道使用。"""
    if not text:
        return ""
    text = text.replace("\\*", "*").replace("\\_", "_").replace("\\`", "`").replace("\\[", "[")
    return re.sub(r"[*_`]", "", text)


def escape_wecom_markdown(text: str) -> str:
    """转义用户内容中的 Markdown 标记，供企业微信自建应用使用。"""
    return re.sub(r"([\\*_`\[\]<>#])", r"\\\1", text)


def _split(csv: str) -> list[str]:
    return [x.strip() for x in (csv or "").replace("，", ",").split(",") if x.strip()]


# ---- 各渠道发送实现（失败抛异常） ------------------------------------------ #
def _send_telegram(conf: dict, subject: str, text: str) -> None:
    token = conf.get("bot_token")
    chat_id = conf.get("chat_id")
    if not token or not chat_id:
        raise RuntimeError("Telegram 未配置 Bot Token 或 Chat ID")
    telegram.send_message(
        chat_id, text, token=token,
        api_base=conf.get("api_base") or None, proxy=conf.get("proxy") or None,
        disable_web_page_preview=bool(conf.get("disable_web_page_preview")),
    )


def _send_feishu(conf: dict, subject: str, text: str) -> None:
    app_id, secret = conf.get("app_id"), conf.get("app_secret")
    chat_ids = _split(conf.get("chat_ids", ""))
    if not app_id or not secret or not chat_ids:
        raise RuntimeError("飞书未配置 App ID / Secret / Chat IDs")
    with outbound.client(timeout=15) as c:
        r = c.post(
            "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal",
            json={"app_id": app_id, "app_secret": secret},
        )
        r.raise_for_status()
        token = r.json().get("tenant_access_token")
        if not token:
            raise RuntimeError(f"飞书获取 token 失败：{r.text}")
        body_text = f"{subject}\n\n{text}" if subject else text
        for cid in chat_ids:
            resp = c.post(
                "https://open.feishu.cn/open-apis/im/v1/messages",
                params={"receive_id_type": "chat_id"},
                headers={"Authorization": f"Bearer {token}"},
                json={"receive_id": cid, "msg_type": "text",
                      "content": json.dumps({"text": body_text}, ensure_ascii=False)},
            )
            data = resp.json()
            if data.get("code", 0) != 0:
                raise RuntimeError(f"飞书发送失败（{cid}）：{data.get('msg')}")


def _send_qq(conf: dict, subject: str, text: str) -> None:
    app_id, secret = conf.get("app_id"), conf.get("app_secret")
    groups = _split(conf.get("group_ids", ""))
    users = _split(conf.get("user_ids", ""))
    if not app_id or not secret:
        raise RuntimeError("QQ 未配置 App ID / Secret")
    if not groups and not users:
        raise RuntimeError("QQ 未填写任何群聊或私聊 OpenID")
    body_text = f"{subject}\n\n{text}" if subject else text
    with outbound.client(timeout=15) as c:
        r = c.post("https://bots.qq.com/app/getAppAccessToken",
                   json={"appId": app_id, "clientSecret": secret})
        r.raise_for_status()
        token = r.json().get("access_token")
        if not token:
            raise RuntimeError(f"QQ 获取 access_token 失败：{r.text}")
        headers = {"Authorization": f"QQBot {token}", "Content-Type": "application/json"}
        for gid in groups:
            resp = c.post(f"https://api.sgroup.qq.com/v2/groups/{gid}/messages",
                          headers=headers, json={"content": body_text, "msg_type": 0})
            if resp.status_code >= 300:
                raise RuntimeError(f"QQ 群 {gid} 发送失败：{resp.text}")
        for uid in users:
            resp = c.post(f"https://api.sgroup.qq.com/v2/users/{uid}/messages",
                          headers=headers, json={"content": body_text, "msg_type": 0})
            if resp.status_code >= 300:
                raise RuntimeError(f"QQ 用户 {uid} 发送失败：{resp.text}")


def _send_bark(conf: dict, subject: str, text: str) -> None:
    urls = [u for u in (conf.get("urls") or []) if u]
    if not urls:
        raise RuntimeError("Bark 未配置任何目标 URL")
    payload = {"title": subject or "省心订阅 EasySub", "body": text}
    if conf.get("group"):
        payload["group"] = conf["group"]
    if conf.get("level"):
        payload["level"] = conf["level"]
    if conf.get("icon"):
        payload["icon"] = conf["icon"]
    with outbound.client(timeout=15) as c:
        for url in urls:
            resp = c.post(url.rstrip("/"), json=payload)
            resp.raise_for_status()
            if resp.json().get("code", 200) not in (200, 0):
                raise RuntimeError(f"Bark 推送失败：{resp.text}")


def _send_email(conf: dict, subject: str, text: str) -> None:
    host = conf.get("host")
    to_list = _split(conf.get("to", ""))
    sender = conf.get("from") or conf.get("username")
    if not host or not to_list or not sender:
        raise RuntimeError("Email 未配置 SMTP 主机 / 发件人 / 收件人")
    port = int(conf.get("port") or (465 if conf.get("ssl") else 587))
    msg = EmailMessage()
    msg["Subject"] = subject or "省心订阅 EasySub 通知"
    msg["From"] = sender
    msg["To"] = ", ".join(to_list)
    msg.set_content(text)
    user, pwd = conf.get("username"), conf.get("password")
    if conf.get("ssl"):
        ctx = ssl.create_default_context()
        with outbound.CheckedSMTPSSL(host, port, timeout=20, context=ctx) as s:
            if user:
                s.login(user, pwd)
            s.send_message(msg)
    else:
        with outbound.CheckedSMTP(host, port, timeout=20) as s:
            try:
                s.starttls(context=ssl.create_default_context())
            except smtplib.SMTPException:
                pass
            if user:
                s.login(user, pwd)
            s.send_message(msg)


def _send_pushplus(conf: dict, subject: str, text: str) -> None:
    token = conf.get("token")
    if not token:
        raise RuntimeError("Pushplus 未配置 Token")
    body = {"token": token, "title": subject or "省心订阅 EasySub 通知",
            "content": text, "template": "txt"}
    if conf.get("topic"):
        body["topic"] = conf["topic"]
    if conf.get("channel"):
        body["channel"] = conf["channel"]
    with outbound.client(timeout=15) as c:
        resp = c.post("https://www.pushplus.plus/send", json=body)
        resp.raise_for_status()
        data = resp.json()
        if data.get("code") != 200:
            raise RuntimeError(f"Pushplus 发送失败：{data.get('msg')}")


def _render_template(tpl: str, ctx: dict) -> str:
    def repl(m):
        return str(ctx.get(m.group(1).strip(), m.group(0)))
    return re.sub(r"\{\{\s*(\w+)\s*\}\}", repl, tpl)


def _send_webhook(conf: dict, subject: str, text: str, event: str = "reminder") -> None:
    urls = [u for u in (conf.get("urls") or []) if u]
    if not urls:
        raise RuntimeError("Webhook 未配置任何目标 URL")
    ts = int(time.time())
    ctx = {"text": text, "subject": subject, "event": event, "timestamp": ts}
    rendered = _render_template(conf["template"], ctx) if conf.get("template") else text
    payload = {"text": rendered, "subject": subject, "event": event, "timestamp": ts}
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    headers = {"Content-Type": "application/json"}
    for h in conf.get("headers") or []:
        k, v = (h.get("key"), h.get("value")) if isinstance(h, dict) else (None, None)
        if k and k.lower() not in ("content-type", "x-easysub-signature"):
            headers[k] = v
    if conf.get("secret"):
        sig = hmac.new(conf["secret"].encode(), raw, hashlib.sha256).hexdigest()
        headers["X-EasySub-Signature"] = sig

    timeout = max(1, int(conf.get("timeout_ms") or 5000)) / 1000
    retries = max(0, int(conf.get("max_retries") or 0))
    last_err = None
    for url in urls:
        for attempt in range(retries + 1):
            try:
                with outbound.client(timeout=timeout) as c:
                    resp = c.post(url, content=raw, headers=headers)
                    resp.raise_for_status()
                last_err = None
                break
            except Exception as e:  # noqa: BLE001
                last_err = e
        if last_err:
            raise RuntimeError(f"Webhook 发送失败（{url}）：{last_err}")


def _send_serverchan(conf: dict, subject: str, text: str) -> None:
    key = conf.get("sendkey")
    if not key:
        raise RuntimeError("Server酱未配置 SendKey")
    with outbound.client(timeout=15) as c:
        r = c.post(f"https://sctapi.ftqq.com/{key}.send",
                   data={"title": subject or "省心订阅 EasySub", "desp": text})
        r.raise_for_status()
        if r.json().get("code", 0) != 0:
            raise RuntimeError(f"Server酱发送失败：{r.text}")


# ---- 企业微信（群机器人 / 自建应用） --------------------------------------- #
WECOM_DEFAULT_BASE = "https://qyapi.weixin.qq.com"
# 自建应用的 access_token 缓存：key -> (token, 过期时间戳)。企业微信对 gettoken 有频率限制，
# 且同一 Secret 重复获取会顶掉旧 token，因此必须缓存复用（官方有效期 7200s）。
_WECOM_TOKENS: dict[str, tuple[str, float]] = {}
# 需要重新获取 token 的错误码：40014 不合法的 access_token / 42001 已过期 / 41001 缺少 token
_WECOM_TOKEN_ERRS = {40014, 42001, 41001}


def _trunc_bytes(text: str, limit: int) -> str:
    """按 UTF-8 字节数截断（企业微信 text 上限 2048B、markdown 4096B、textcard 描述 512B）。"""
    raw = (text or "").encode("utf-8")
    if len(raw) <= limit:
        return text or ""
    return raw[: limit - 3].decode("utf-8", "ignore") + "..."


def wecom_api_base(conf: dict) -> str:
    """API 代理地址；留空用官方域名。容忍用户把 /cgi-bin 一起粘进来。"""
    base = (conf.get("proxy_base") or "").strip().rstrip("/")
    if not base:
        return WECOM_DEFAULT_BASE
    if not base.startswith(("http://", "https://")):
        base = "https://" + base
    if base.endswith("/cgi-bin"):
        base = base[: -len("/cgi-bin")]
    return base


def wecom_token(conf: dict, force: bool = False) -> str:
    """获取（并缓存）自建应用 access_token。"""
    corp_id = (conf.get("corp_id") or "").strip()
    secret = (conf.get("secret") or "").strip()
    if not corp_id or not secret:
        raise RuntimeError("企业微信自建应用未配置企业ID / 应用Secret")
    base = wecom_api_base(conf)
    key = f"{base}|{corp_id}|{hashlib.sha256(secret.encode()).hexdigest()[:16]}"
    hit = _WECOM_TOKENS.get(key)
    if hit and not force and hit[1] > time.time():
        return hit[0]
    with outbound.client(timeout=15) as c:
        r = c.get(f"{base}/cgi-bin/gettoken",
                  params={"corpid": corp_id, "corpsecret": secret})
        r.raise_for_status()
        data = r.json()
    token = data.get("access_token")
    if data.get("errcode", 0) != 0 or not token:
        raise RuntimeError(
            f"企业微信获取 access_token 失败：{data.get('errcode')} {data.get('errmsg')}"
            "（请检查企业ID / 应用Secret，以及是否已在「企业可信IP」放行服务器出口 IP）"
        )
    ttl = int(data.get("expires_in") or 7200)
    _WECOM_TOKENS[key] = (token, time.time() + max(60, ttl - 200))  # 提前 200s 续期
    return token


def wecom_agent_info(conf: dict) -> dict:
    """读取自建应用信息（校验配置用）：返回应用名、可见范围人数等。"""
    agent_id = str(conf.get("agent_id") or "").strip()
    if not agent_id:
        raise RuntimeError("企业微信自建应用未配置应用ID（AgentId）")
    base = wecom_api_base(conf)
    for attempt in (0, 1):
        token = wecom_token(conf, force=bool(attempt))
        with outbound.client(timeout=15) as c:
            r = c.get(f"{base}/cgi-bin/agent/get",
                      params={"access_token": token, "agentid": agent_id})
            r.raise_for_status()
            data = r.json()
        code = data.get("errcode", 0)
        if code in _WECOM_TOKEN_ERRS and attempt == 0:
            continue
        if code != 0:
            raise RuntimeError(f"企业微信读取应用失败：{code} {data.get('errmsg')}")
        allow = data.get("allow_userinfos") or {}
        return {
            "agentid": data.get("agentid"),
            "name": data.get("name"),
            "square_logo_url": data.get("square_logo_url"),
            "users": len(allow.get("user") or []),
            "parties": len((data.get("allow_partys") or {}).get("partyid") or []),
            "tags": len((data.get("allow_tags") or {}).get("tagid") or []),
        }
    raise RuntimeError("企业微信读取应用失败：access_token 反复失效")


def _uses_wecom_app_markdown(conf: dict) -> bool:
    return conf.get("mode") == "app" and (conf.get("msg_type") or "").strip() == "markdown"


def _truncate_wecom_app_markdown(text: str) -> str:
    """在完整行后截断，保留已生成的加粗和链接标记。"""
    limit = _WECOM_APP_MARKDOWN_LIMIT
    if len(text.encode("utf-8")) <= limit:
        return text
    suffix = "\n…"
    remaining = limit - len(suffix.encode("utf-8"))
    lines = []
    for line in text.split("\n"):
        size = len(line.encode("utf-8")) + (1 if lines else 0)
        if size > remaining:
            break
        lines.append(line)
        remaining -= size
    body = "\n".join(lines).rstrip()
    return body + suffix if body else "…"


def _wecom_payload(conf: dict, subject: str, text: str) -> dict:
    """按消息类型构造消息体（text / markdown / textcard）。"""
    msg_type = (conf.get("msg_type") or "text").strip()
    if _uses_wecom_app_markdown(conf):
        return {"msgtype": "markdown", "markdown": {"content": _truncate_wecom_app_markdown(text)}}

    body_text = f"{subject}\n\n{text}" if subject else text
    if msg_type == "markdown":
        return {"msgtype": "markdown",
                "markdown": {"content": _trunc_bytes(body_text, _WECOM_ROBOT_MARKDOWN_LIMIT)}}
    if msg_type == "textcard":
        return {"msgtype": "textcard", "textcard": {
            "title": _trunc_bytes(subject or "省心订阅 EasySub", 128),
            "description": _trunc_bytes(text, _WECOM_CARD_DESCRIPTION_LIMIT),
            "url": conf.get("card_url") or "https://github.com/suyijun8182/easysub",
            "btntxt": "查看详情",
        }}
    return {"msgtype": "text", "text": {"content": _trunc_bytes(body_text, _WECOM_TEXT_LIMIT)}}


def _send_wecom_robot(conf: dict, subject: str, text: str) -> None:
    """群机器人 Webhook 模式。"""
    url = (conf.get("url") or "").strip()
    if not url:
        raise RuntimeError("企业微信未配置群机器人 Webhook")
    payload = _wecom_payload(conf, subject, text)
    if payload["msgtype"] == "textcard":  # 群机器人不支持 textcard，降级为 text
        payload = _wecom_payload({**conf, "msg_type": "text"}, subject, text)
    with outbound.client(timeout=15) as c:
        r = c.post(url, json=payload)
        r.raise_for_status()
        data = r.json()
        if data.get("errcode", 0) != 0:
            raise RuntimeError(f"企业微信群机器人发送失败：{data.get('errcode')} {data.get('errmsg')}")


def _send_wecom_app(conf: dict, subject: str, text: str) -> None:
    """自建应用模式（企业ID + 应用ID + Secret），与 CMSHelp「企业微信配置」一致。"""
    agent_id = str(conf.get("agent_id") or "").strip()
    if not agent_id:
        raise RuntimeError("企业微信自建应用未配置应用ID（AgentId）")
    to_user = (conf.get("to_user") or "").strip()
    to_party = (conf.get("to_party") or "").strip()
    to_tag = (conf.get("to_tag") or "").strip()
    if not (to_user or to_party or to_tag):
        to_user = "@all"  # 三者全空则发给应用可见范围内全部成员
    payload = _wecom_payload(conf, subject, text)
    payload.update({"touser": to_user, "toparty": to_party, "totag": to_tag,
                    "agentid": int(agent_id) if agent_id.isdigit() else agent_id,
                    "safe": 0, "enable_duplicate_check": 0})
    base = wecom_api_base(conf)
    for attempt in (0, 1):  # token 失效时强制刷新重试一次
        token = wecom_token(conf, force=bool(attempt))
        with outbound.client(timeout=15) as c:
            r = c.post(f"{base}/cgi-bin/message/send",
                       params={"access_token": token}, json=payload)
            r.raise_for_status()
            data = r.json()
        code = data.get("errcode", 0)
        if code in _WECOM_TOKEN_ERRS and attempt == 0:
            continue
        if code != 0:
            hint = ""
            if code == 81013:
                hint = "（接收人不在应用可见范围内，请到「应用管理→可见范围」添加成员）"
            elif code in (60020, 301014):
                hint = "（服务器 IP 未在「企业可信IP」白名单中，或需要配置 API 代理）"
            elif code == 40056:
                hint = "（应用ID AgentId 不正确）"
            raise RuntimeError(f"企业微信发送失败：{code} {data.get('errmsg')}{hint}")
        # errcode=0 但接收人被剔除时，消息实际没人收到，需要报错而不是假装成功
        invalid = [str(data.get(k) or "").strip("| ") for k in
                   ("invaliduser", "invalidparty", "invalidtag")]
        invalid = [v for v in invalid if v]
        if invalid:
            raise RuntimeError(
                f"企业微信部分接收人无效：{' / '.join(invalid)}"
                "（请核对成员 UserID，并确认其在应用可见范围内）"
            )
        return


def _send_wecom(conf: dict, subject: str, text: str) -> None:
    if (conf.get("mode") or "webhook") == "app":
        _send_wecom_app(conf, subject, text)
    else:
        _send_wecom_robot(conf, subject, text)


def _send_dingtalk(conf: dict, subject: str, text: str) -> None:
    url = conf.get("url")
    if not url:
        raise RuntimeError("钉钉未配置机器人 Webhook")
    secret = conf.get("secret")
    if secret:
        ts = str(round(time.time() * 1000))
        sign = urllib.parse.quote_plus(base64.b64encode(
            hmac.new(secret.encode(), f"{ts}\n{secret}".encode(), hashlib.sha256).digest()
        ))
        url = f"{url}&timestamp={ts}&sign={sign}"
    body_text = f"{subject}\n\n{text}" if subject else text
    with outbound.client(timeout=15) as c:
        r = c.post(url, json={"msgtype": "text", "text": {"content": body_text}})
        r.raise_for_status()
        if r.json().get("errcode", 0) != 0:
            raise RuntimeError(f"钉钉发送失败：{r.text}")


def _send_discord(conf: dict, subject: str, text: str) -> None:
    url = conf.get("url")
    if not url:
        raise RuntimeError("Discord 未配置 Webhook URL")
    content = f"**{subject}**\n{text}" if subject else text
    with outbound.client(timeout=15) as c:
        c.post(url, json={"content": content[:_DISCORD_CONTENT_LIMIT]}).raise_for_status()


def _send_slack(conf: dict, subject: str, text: str) -> None:
    url = conf.get("url")
    if not url:
        raise RuntimeError("Slack 未配置 Webhook URL")
    body_text = f"*{subject}*\n{text}" if subject else text
    with outbound.client(timeout=15) as c:
        c.post(url, json={"text": body_text}).raise_for_status()


def _send_ntfy(conf: dict, subject: str, text: str) -> None:
    server = (conf.get("server") or "https://ntfy.sh").rstrip("/")
    topic = conf.get("topic")
    if not topic:
        raise RuntimeError("ntfy 未配置 Topic")
    body = f"{subject}\n\n{text}" if subject else text
    headers = {}
    if conf.get("token"):
        headers["Authorization"] = f"Bearer {conf['token']}"
    with outbound.client(timeout=15) as c:
        c.post(f"{server}/{topic}", content=body.encode("utf-8"), headers=headers).raise_for_status()


def _send_gotify(conf: dict, subject: str, text: str) -> None:
    server = (conf.get("server") or "").rstrip("/")
    token = conf.get("token")
    if not server or not token:
        raise RuntimeError("Gotify 未配置 Server / Token")
    with outbound.client(timeout=15) as c:
        c.post(f"{server}/message", params={"token": token},
               json={"title": subject or "省心订阅 EasySub", "message": text,
                     "priority": int(conf.get("priority") or 5)}).raise_for_status()


_SENDERS = {
    "telegram": _send_telegram,
    "feishu": _send_feishu,
    "qq": _send_qq,
    "bark": _send_bark,
    "email": _send_email,
    "pushplus": _send_pushplus,
    "serverchan": _send_serverchan,
    "wecom": _send_wecom,
    "dingtalk": _send_dingtalk,
    "discord": _send_discord,
    "slack": _send_slack,
    "ntfy": _send_ntfy,
    "gotify": _send_gotify,
    "webhook": _send_webhook,
}


def _notification_body(
    channel: str, conf: dict, subject: str, text_plain: str,
    text_md: str | None, text_wecom_md: str | None,
) -> str:
    if channel == "telegram":
        return text_md or text_plain
    if channel == "wecom" and _uses_wecom_app_markdown(conf):
        if text_wecom_md:
            return text_wecom_md
        body = escape_wecom_markdown(text_plain)
        title = escape_wecom_markdown(" ".join(subject.splitlines()))
        return f"**{title}**\n\n{body}" if title else body
    return text_plain


def send_one(
    channel: str, conf: dict, subject: str, text: str, *, text_wecom_md: str | None = None,
) -> None:
    """按单个渠道配置发送（供测试按钮使用）。失败抛异常。"""
    fn = _SENDERS.get(channel)
    if not fn:
        raise RuntimeError(f"未知渠道：{channel}")
    body = _notification_body(channel, conf, subject, _strip_md(text), text, text_wecom_md)
    fn(conf, subject, body)


def in_quiet_hours(user) -> bool:
    """当前本地时间是否落在用户设置的免打扰时段内。支持跨午夜（如 23:00-07:00）。"""
    st = getattr(user, "notify_settings", None) or {}
    q1, q2 = st.get("quiet_start"), st.get("quiet_end")
    if not q1 or not q2:
        return False
    now = time.strftime("%H:%M")
    if q1 <= q2:
        return q1 <= now < q2
    return now >= q1 or now < q2  # 跨午夜窗口


@dataclass(frozen=True)
class AutoRenewalChange:
    name: str
    old_due: date
    next_due: date
    category_id: int | None
    category_name: str


def _escape_telegram_markdown(text: str) -> str:
    return re.sub(r"([_*`\[])", r"\\\1", text)


def _utf8_size(text: str) -> int:
    return len(text.encode("utf-8"))


def _utf16_size(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def _renewal_summary_budget(channel: str, conf: dict, subject: str) -> tuple[int | None, Callable[[str], int]]:
    if channel == "telegram":
        return 4096, _utf16_size
    if channel == "discord":
        return _DISCORD_CONTENT_LIMIT - _utf16_size(f"**{subject}**\n"), _utf16_size
    if channel == "wecom":
        msg_type = (conf.get("msg_type") or "text").strip()
        if _uses_wecom_app_markdown(conf):
            return _WECOM_APP_MARKDOWN_LIMIT, _utf8_size
        if conf.get("mode") == "app" and msg_type == "textcard":
            return _WECOM_CARD_DESCRIPTION_LIMIT, _utf8_size
        limit = _WECOM_ROBOT_MARKDOWN_LIMIT if msg_type == "markdown" else _WECOM_TEXT_LIMIT
        return limit - _utf8_size(f"{subject}\n\n"), _utf8_size
    if channel == "ntfy":
        return 4096 - _utf8_size(f"{subject}\n\n"), _utf8_size
    return None, len


def _summary_label(label: str, escape: Callable[[str], str], size: Callable[[str], int], limit: int | None) -> str:
    label = " ".join(label.splitlines())
    rendered = escape(label)
    if limit is None or size(rendered) <= limit:
        return rendered
    # 单个名称已超出一条消息的容量时，保留完整的到期日期和 Markdown 转义。
    low, high = 0, len(label)
    while low < high:
        middle = (low + high + 1) // 2
        if size(escape(label[:middle]) + "…") <= limit:
            low = middle
        else:
            high = middle - 1
    return escape(label[:low]) + "…"


def _renewal_summary_parts(
    channel: str, conf: dict, subject: str, renewed_on: date,
    groups: dict[tuple[int | None, str], list[AutoRenewalChange]],
) -> Iterator[str]:
    limit, size = _renewal_summary_budget(channel, conf, subject)
    header = f"📅 处理日期：{renewed_on}"
    escape = str
    if channel == "telegram":
        header = f"*{subject}*\n\n{header}"
        escape = _escape_telegram_markdown
    elif channel == "wecom" and (conf.get("msg_type") or "").strip() == "markdown":
        if _uses_wecom_app_markdown(conf):
            header = f"**{subject}**\n\n{header}"
        escape = escape_wecom_markdown

    header_size = size(header)
    category_limit = None
    if limit is not None:
        # 极长的分类名称也须为项目名称和完整日期留出空间。
        label_budget = limit - header_size - size(f"\n\n📁 \n•  → {renewed_on}")
        category_limit = label_budget * 2 // 3
    lines = [header]
    used = header_size
    for category in sorted(groups, key=lambda key: key[0] is None):
        heading = f"📁 {_summary_label(category[1], escape, size, category_limit)}"
        heading_size = size(f"\n\n{heading}")
        start_category = True
        for change in groups[category]:
            suffix = f" → {change.next_due}"
            name_limit = None if limit is None else limit - header_size - heading_size - size(f"\n• {suffix}")
            row = f"• {_summary_label(change.name, escape, size, name_limit)}{suffix}"
            row_size = size(f"\n{row}")
            if limit is not None and used + (heading_size if start_category else 0) + row_size > limit:
                yield "\n".join(lines)
                lines = [header]
                used = header_size
                start_category = True
            if start_category:
                lines.extend(("", heading))
                used += heading_size
                start_category = False
            lines.append(row)
            used += row_size
    if len(lines) > 1:
        yield "\n".join(lines)


def dispatch_auto_renewal_summary(user, renewed_on: date, changes: list[AutoRenewalChange]) -> list[dict]:
    if not changes or (getattr(user, "notify_settings", None) or {}).get("renewal_notice_enabled") is False:
        return []
    groups: dict[tuple[int | None, str], list[AutoRenewalChange]] = {}
    for change in changes:
        groups.setdefault((change.category_id, change.category_name), []).append(change)

    subject = f"✅ 自动续费账期已顺延 · {len(changes)} 项"
    config = load_config(user)
    results = []
    for channel in CHANNELS:
        conf = config.get(channel, {})
        if not conf.get("enabled"):
            continue
        for part, body in enumerate(_renewal_summary_parts(channel, conf, subject, renewed_on, groups), start=1):
            result = _dispatch_channel(channel, conf, subject, body, event="renewal",
                                       text_md=body, text_wecom_md=body)
            results.append({**result, "part": part})
    return results


def dispatch_renewal_notice(user, name: str, renewed_on, next_due,
                            mode: str = "today", automatic: bool = False) -> list[dict]:
    """发送续费结果通知。通知开关默认开启，失败不会影响续费事务。"""
    st = getattr(user, "notify_settings", None) or {}
    if st.get("renewal_notice_enabled", True) is False:
        return []
    title = "自动续费账期已顺延" if automatic else "续费成功"
    method = "自动顺延" if automatic else ("保号 / 提前续费" if mode == "today" else "常规循环")

    def render(display_name: str, bold: str = "") -> str:
        return (
            f"✅ {bold}{title}{bold}\n\n"
            f"项目：{bold}{display_name}{bold}\n"
            f"处理日期：{renewed_on}\n"
            f"方式：{method}\n"
            f"下次到期：{bold}{next_due}{bold}"
        )

    name = str(name)
    md_name = _escape_telegram_markdown(name)
    wecom_name = escape_wecom_markdown(" ".join(name.splitlines()))
    return dispatch(
        user, title, render(name), text_md=render(md_name), event="renewal",
        text_wecom_md=render(wecom_name, "**"),
    )


def redact_error(err: Exception | str, conf: dict | None = None) -> str:
    """脱敏渠道异常信息，避免将 Bot Token / Webhook 密钥 / 密码写入响应或日志。"""
    if isinstance(err, outbound.OutboundBlocked):
        return str(err)[:300]
    raw = f"{type(err).__name__}: {err}" if isinstance(err, Exception) else str(err)
    if isinstance(conf, dict):
        for k, v in conf.items():
            if not isinstance(v, str) or len(v) < 6:
                continue
            kl = k.lower()
            if any(s in kl for s in ("token", "secret", "password", "pass", "key", "webhook", "url", "proxy")):
                raw = raw.replace(v, "***")
    # 兜底脱敏 URL 中的常见密钥查询参数和 Telegram bot token
    raw = re.sub(r"bot\d+:[A-Za-z0-9_\-]{10,}", "bot***", raw)
    raw = re.sub(r"(?i)([?&](?:key|token|secret|access_token|sign|password)=)[^&\s]+", r"\1***", raw)
    raw = re.sub(r"(?i)(https?://)[^/@\s]+:[^/@\s]+@", r"\1***:***@", raw)
    return raw[:300]


def _dispatch_channel(
    channel: str, conf: dict, subject: str, text_plain: str, event: str,
    *, text_md: str | None = None, text_wecom_md: str | None = None,
) -> dict:
    try:
        if channel == "webhook":
            _send_webhook(conf, subject, text_plain, event=event)
        else:
            body = _notification_body(channel, conf, subject, text_plain, text_md, text_wecom_md)
            _SENDERS[channel](conf, subject, body)
        return {"channel": channel, "ok": True}
    except Exception as e:  # noqa: BLE001
        return {"channel": channel, "ok": False, "error": redact_error(e, conf)}


def dispatch(
    user,
    subject: str,
    text_plain: str,
    text_md: str | None = None,
    event: str = "reminder",
    only_channels: set[str] | None = None,
    *,
    text_wecom_md: str | None = None,
) -> list[dict]:
    """向该用户已启用渠道推送（可限定 only_channels）。返回每个渠道的结果列表。"""
    cfg = load_config(user)
    results: list[dict] = []
    for channel in CHANNELS:
        if only_channels is not None and channel not in only_channels:
            continue
        conf = cfg.get(channel, {})
        if not conf.get("enabled"):
            continue
        results.append(_dispatch_channel(channel, conf, subject, text_plain, event,
                                         text_md=text_md, text_wecom_md=text_wecom_md))
    return results
