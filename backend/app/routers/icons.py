import html
import os
import re
import threading
import time
import uuid

import httpx
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, RedirectResponse, Response
from pydantic import BaseModel
from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from app import activity, database, icon_library, outbound
from app.database import get_db
from app.deps import get_admin_user, get_current_user
from app.models import IconLibraryItem, Subscription, User

router = APIRouter(prefix="/api/icons", tags=["icons"])

UPLOAD_DIR = os.path.join("data", "icons")
LIBRARY_DIR = os.path.join("data", "icons", "library")
ALLOWED = {".png", ".jpg", ".jpeg", ".svg", ".webp", ".gif", ".ico"}
MAX_BYTES = 2 * 1024 * 1024  # 2MB
# 镜像与源码中内置的服务图标目录（构建时从 frontend/public/preview-icons 复制到 frontend_dist）
BUNDLED_DIRS = (
    os.path.join("frontend_dist", "preview-icons"),
    os.path.join("..", "frontend", "public", "preview-icons"),
)
FETCH_TIMEOUT = 4
FAILURE_TTL = 6 * 3600
SVG_IMAGE_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox",
    "X-Content-Type-Options": "nosniff",
}
_failed: dict[str, float] = {}
_client: httpx.Client | None = None
_client_lock = threading.Lock()


def _favicon_client() -> httpx.Client:
    """复用单个 httpx.Client，避免每次请求重复加载 CA 证书拖慢响应。"""
    global _client
    with _client_lock:
        if _client is None:
            _client = httpx.Client(timeout=FETCH_TIMEOUT, follow_redirects=True)
        return _client


def _fetch_favicon(domain: str) -> bytes:
    resp = _favicon_client().get(
        "https://www.google.com/s2/favicons", params={"domain": domain, "sz": 128}
    )
    resp.raise_for_status()
    return resp.content


def placeholder_svg(name: str) -> str:
    letter = html.escape((name or "?").strip()[:1].upper() or "?")
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
        '<rect width="64" height="64" rx="14" fill="#eef0ff"/>'
        f'<text x="32" y="43" text-anchor="middle" fill="#5b5bd6" font-size="34" font-family="sans-serif">{letter}</text>'
        "</svg>"
    )


def _contained(directory: str, name: str) -> str | None:
    root = os.path.realpath(directory)
    candidate = os.path.realpath(os.path.join(root, name))
    try:
        inside = os.path.commonpath([root, candidate]) == root
    except ValueError:
        return None
    return candidate if inside and os.path.isfile(candidate) else None


class IconUrlIn(BaseModel):
    url: str
    library_name: str | None = None
    domain: str | None = None
    category: str = "other"


class IconItemIn(BaseModel):
    name: str
    domain: str | None = None
    category: str = "other"
    icon_url: str
    slug: str | None = None
    local_filename: str | None = None
    is_enabled: bool = True
    global_item: bool = False


class IconRenameIn(BaseModel):
    name: str | None = None
    slug: str | None = None
    local_filename: str | None = None


def _library_slug_of(icon_url: str | None) -> str | None:
    if not icon_url or not icon_url.startswith("/api/icons/library/"):
        return None
    raw = icon_url[len("/api/icons/library/"):].split("?", 1)[0].strip()
    if not raw or "/" in raw or "\\" in raw:
        return None
    if raw.lower().endswith(".png"):
        raw = raw[:-4]
    return raw or None


def _normalize_domain(raw: str | None) -> str | None:
    s = (raw or "").strip()
    if not s:
        return None
    s = re.sub(r"^https?://", "", s, flags=re.IGNORECASE).strip("/")
    return s[:255] or None


def _sanitize_slug(raw: str) -> str:
    s = (raw or "").strip()
    if s.lower().endswith(".png"):
        s = s[:-4]
    s = re.sub(r"\s+", "-", s)
    if not s or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.\-]{0,127}", s):
        raise HTTPException(400, "图标标识仅支持字母、数字、点、下划线和短横线，且须以字母或数字开头")
    return s


def _local_filename_of(icon_url: str | None) -> str | None:
    if not icon_url or not icon_url.startswith("/static/icons/"):
        return None
    name = icon_url[len("/static/icons/"):].split("?", 1)[0].strip()
    if not name or "/" in name or "\\" in name or name in (".", ".."):
        return None
    return name


def _rename_local_file(old_url: str, desired_name: str) -> str:
    old_name = _local_filename_of(old_url)
    if not old_name:
        raise HTTPException(400, "仅本地上传的图标文件支持重命名文件名")
    old_path = _contained(UPLOAD_DIR, old_name)
    if not old_path:
        raise HTTPException(404, "原本地图标文件不存在")
    old_ext = os.path.splitext(old_name)[1].lower()
    raw = (desired_name or "").strip()
    if "/" in raw or "\\" in raw or ".." in raw:
        raise HTTPException(400, "文件名不能包含路径分隔符或 ..")
    stem, ext = os.path.splitext(raw)
    ext = ext.lower()
    if not ext:
        ext = old_ext or ".png"
    elif ext not in ALLOWED:
        raise HTTPException(400, f"不支持的图标扩展名：{ext}")
    if not stem or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.\-]{0,95}", stem):
        raise HTTPException(400, "文件名仅支持字母、数字、点、下划线和短横线，且须以字母或数字开头")
    new_name = f"{stem}{ext}"
    if new_name == old_name:
        return old_url
    root = os.path.realpath(UPLOAD_DIR)
    new_path = os.path.realpath(os.path.join(root, new_name))
    if os.path.commonpath([root, new_path]) != root:
        raise HTTPException(400, "非法文件名")
    if os.path.exists(new_path):
        raise HTTPException(409, f"目标文件名「{new_name}」已存在，请换一个名称")
    os.replace(old_path, new_path)
    return f"/static/icons/{new_name}"


def _sync_subscription_icons(
    db: Session, old_urls: set[str], new_url: str, owner_user_id: int | None
) -> int:
    targets = {u for u in old_urls if u and u != new_url}
    if not targets:
        return 0
    stmt = update(Subscription).where(Subscription.icon.in_(targets))
    if owner_user_id is not None:
        stmt = stmt.where(Subscription.user_id == owner_user_id)
    res = db.execute(stmt.values(icon=new_url))
    return int(res.rowcount or 0)


def _cleanup_orphan_upload(db: Session, old_url: str | None) -> None:
    fname = _local_filename_of(old_url)
    if not fname:
        return
    used_by_lib = db.scalar(
        select(func.count()).select_from(IconLibraryItem).where(IconLibraryItem.icon_url == old_url)
    )
    if used_by_lib:
        return
    used_by_sub = db.scalar(
        select(func.count()).select_from(Subscription).where(Subscription.icon == old_url)
    )
    if used_by_sub:
        return
    path = _contained(UPLOAD_DIR, fname)
    if path:
        try:
            os.remove(path)
        except OSError:
            pass


def _item_out(item: IconLibraryItem, user: User | None = None) -> dict:
    return {
        "id": item.id,
        "slug": item.slug,
        "name": item.name,
        "domain": item.domain or "",
        "category": item.category,
        "category_label": dict(icon_library.CATEGORY_LABELS).get(item.category, item.category),
        "website": f"https://{item.domain}" if item.domain else "",
        "icon": item.icon_url,
        "icon_url": item.icon_url,
        "local_filename": _local_filename_of(item.icon_url) or "",
        "is_global": item.user_id is None,
        "is_builtin": item.is_builtin,
        "is_enabled": item.is_enabled,
        "can_edit": bool(user and (user.is_admin or item.user_id == user.id)),
    }


@router.post("/upload")
async def upload_icon(
    file: UploadFile = File(...),
    library_name: str | None = Form(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """用户上传本地图标；传入名称时同时保存到个人图标库。"""
    ext = os.path.splitext(file.filename or "")[1].lower()
    if ext not in ALLOWED:
        raise HTTPException(400, f"不支持的图标格式：{ext}")
    data = await file.read()
    if len(data) > MAX_BYTES:
        raise HTTPException(400, "图标过大（上限 2MB）")
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    name = re.sub(r"[^A-Za-z0-9_.\-]", "", f"{user.id}_{uuid.uuid4().hex}{ext}")
    with open(os.path.join(UPLOAD_DIR, name), "wb") as f:
        f.write(data)
    url = f"/static/icons/{name}"

    # 订阅页会传入服务名称，让上传的图标立刻成为可复用、可编辑的个人图标。
    item = None
    display_name = (library_name or "").strip()
    if display_name:
        item = IconLibraryItem(
            user_id=user.id,
            slug=f"custom-{user.id}-{uuid.uuid4().hex}",
            name=display_name[:128],
            category="other",
            icon_url=url,
            is_builtin=False,
            is_enabled=True,
        )
        db.add(item)
        db.commit()
        db.refresh(item)
        activity.log("icon.create", f"新增个人图标「{item.name}」", user=user)
    return {"url": url, "item": _item_out(item, user) if item else None}


@router.post("/from-url")
def import_from_url(
    payload: IconUrlIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """从 URL 下载图标并保存到本地；传入名称时同时保存到个人图标库。"""
    url = payload.url.strip()
    if not url.startswith(("http://", "https://")):
        raise HTTPException(400, "请输入 http(s) 图标地址")
    content = bytearray()
    try:
        with outbound.client(timeout=15, follow_redirects=True) as client:
            with client.stream("GET", url) as resp:
                resp.raise_for_status()
                ctype = resp.headers.get("content-type", "")
                for chunk in resp.iter_bytes():
                    content.extend(chunk)
                    if len(content) > MAX_BYTES:
                        raise HTTPException(400, "图标过大（上限 2MB）")
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, outbound.error_summary(e))
    ext = {
        "image/png": ".png",
        "image/jpeg": ".jpg",
        "image/webp": ".webp",
        "image/gif": ".gif",
        "image/svg+xml": ".svg",
        "image/x-icon": ".ico",
        "image/vnd.microsoft.icon": ".ico",
    }.get(ctype.split(";")[0].strip(), os.path.splitext(url.split("?", 1)[0])[1].lower() or ".png")
    if ext not in ALLOWED:
        ext = ".png"
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    name = f"{user.id}_{uuid.uuid4().hex}{ext}"
    with open(os.path.join(UPLOAD_DIR, name), "wb") as f:
        f.write(bytes(content))
    saved_url = f"/static/icons/{name}"

    item = None
    display_name = (payload.library_name or "").strip()
    if display_name:
        item = IconLibraryItem(
            user_id=user.id,
            slug=f"custom-{user.id}-{uuid.uuid4().hex}",
            name=display_name[:128],
            domain=_normalize_domain(payload.domain),
            category=(payload.category or "other").strip()[:64] or "other",
            icon_url=saved_url,
            is_builtin=False,
            is_enabled=True,
        )
        db.add(item)
        db.commit()
        db.refresh(item)
        activity.log("icon.create", f"从 URL 新增个人图标「{item.name}」", user=user)
    return {"url": saved_url, "item": _item_out(item, user) if item else None}


@router.get("/library")
def list_library(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """返回启用中的全局图标和当前用户自己的图标。"""
    rows = db.scalars(
        select(IconLibraryItem)
        .where(
            IconLibraryItem.is_enabled.is_(True),
            or_(IconLibraryItem.user_id.is_(None), IconLibraryItem.user_id == user.id),
        )
        .order_by(IconLibraryItem.user_id.asc(), IconLibraryItem.sort.asc(), IconLibraryItem.name.asc())
    ).all()
    return [_item_out(row, user) for row in rows]


@router.get("/manage")
def manage_library(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """返回图标管理页可见的全局图标和个人图标。"""
    rows = db.scalars(
        select(IconLibraryItem)
        .where(or_(IconLibraryItem.user_id.is_(None), IconLibraryItem.user_id == user.id))
        .order_by(IconLibraryItem.user_id.asc(), IconLibraryItem.sort.asc(), IconLibraryItem.name.asc())
    ).all()
    return {
        "items": [_item_out(row, user) for row in rows],
        "categories": [{"key": key, "label": label} for key, label in icon_library.CATEGORY_LABELS]
        + [{"key": "other", "label": "其它 / Other"}],
    }


@router.post("/manage")
def create_library_item(
    payload: IconItemIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    name = payload.name.strip()
    icon_url = payload.icon_url.strip()
    if not name or not icon_url:
        raise HTTPException(400, "名称和图标地址不能为空")
    if payload.global_item and not user.is_admin:
        raise HTTPException(403, "只有管理员可以新增全局图标")
    if payload.slug and payload.slug.strip():
        slug = _sanitize_slug(payload.slug)
        if db.scalar(select(IconLibraryItem).where(IconLibraryItem.slug == slug)):
            raise HTTPException(409, f"图标标识「{slug}」已存在")
    else:
        slug = f"custom-{user.id}-{uuid.uuid4().hex}"
    if payload.local_filename and payload.local_filename.strip() and _local_filename_of(icon_url):
        icon_url = _rename_local_file(icon_url, payload.local_filename)
    row = IconLibraryItem(
        user_id=None if payload.global_item else user.id,
        slug=slug,
        name=name[:128],
        domain=_normalize_domain(payload.domain),
        category=(payload.category or "other").strip()[:64] or "other",
        icon_url=icon_url[:512],
        is_builtin=False,
        is_enabled=payload.is_enabled,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    activity.log("icon.create", f"新增{'全局' if row.user_id is None else '个人'}图标「{row.name}」", user=user)
    return _item_out(row, user)


@router.put("/manage/{item_id}")
def update_library_item(
    item_id: int,
    payload: IconItemIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    row = db.get(IconLibraryItem, item_id)
    if not row or (row.user_id is not None and row.user_id != user.id) or (row.user_id is None and not user.is_admin):
        raise HTTPException(404, "图标不存在或无权修改")
    if payload.global_item != (row.user_id is None) and not user.is_admin:
        raise HTTPException(403, "只有管理员可以切换图标归属")

    name = payload.name.strip()
    icon_url = payload.icon_url.strip()
    if not name or not icon_url:
        raise HTTPException(400, "名称和图标地址不能为空")

    was_global = row.user_id is None
    old_slug = row.slug
    old_icon_url = row.icon_url
    old_lib_url = f"/api/icons/library/{old_slug}.png"

    new_slug = old_slug
    slug_changed_explicitly = (
        payload.slug is not None and payload.slug.strip() and payload.slug.strip() != old_slug
    )
    if slug_changed_explicitly:
        new_slug = _sanitize_slug(payload.slug)
    elif old_icon_url == old_lib_url and icon_url != old_icon_url:
        # 用户直接在「图标地址」中修改 /api/icons/library/<slug>.png 时，自动联动重命名 slug
        inferred_slug = _library_slug_of(icon_url)
        if inferred_slug and inferred_slug != old_slug:
            new_slug = _sanitize_slug(inferred_slug)
            icon_url = f"/api/icons/library/{new_slug}.png"

    if new_slug != old_slug:
        conflict = db.scalar(
            select(IconLibraryItem).where(
                IconLibraryItem.slug == new_slug, IconLibraryItem.id != row.id
            )
        )
        if conflict:
            raise HTTPException(409, f"图标标识「{new_slug}」已存在")
        if icon_url == old_lib_url:
            icon_url = f"/api/icons/library/{new_slug}.png"

    renamed_in_place = False
    old_local = _local_filename_of(old_icon_url)
    cur_local = _local_filename_of(icon_url)
    if (
        payload.local_filename is not None
        and payload.local_filename.strip()
        and cur_local
        and payload.local_filename.strip() != cur_local
        and _contained(UPLOAD_DIR, cur_local)
    ):
        icon_url = _rename_local_file(icon_url, payload.local_filename)
        renamed_in_place = True
    elif (
        old_local
        and cur_local
        and cur_local != old_local
        and _contained(UPLOAD_DIR, old_local)
        and not _contained(UPLOAD_DIR, cur_local)
    ):
        # 用户直接在「图标地址」中把 /static/icons/旧名.png 改成新名时，自动重命名原文件
        icon_url = _rename_local_file(old_icon_url, cur_local)
        renamed_in_place = True

    row.slug = new_slug
    row.name = name[:128]
    row.domain = _normalize_domain(payload.domain)
    row.category = (payload.category or "other").strip()[:64] or "other"
    row.icon_url = icon_url[:512]
    row.is_enabled = payload.is_enabled
    if user.is_admin:
        row.user_id = None if payload.global_item else user.id

    old_urls = {old_icon_url}
    if new_slug != old_slug:
        old_urls.add(old_lib_url)
    sync_owner = None if (was_global or row.user_id is None) else row.user_id
    updated_subs = _sync_subscription_icons(db, old_urls, row.icon_url, sync_owner)
    db.commit()

    if not renamed_in_place and old_icon_url != row.icon_url:
        _cleanup_orphan_upload(db, old_icon_url)

    activity.log(
        "icon.update",
        f"更新图标「{row.name}」" + (f"（同步 {updated_subs} 个订阅）" if updated_subs else ""),
        user=user,
    )
    return {**_item_out(row, user), "updated_subscriptions": updated_subs}


@router.post("/manage/{item_id}/rename")
def rename_library_item(
    item_id: int,
    payload: IconRenameIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """快速重命名图标（支持修改显示名称、库路径 Slug 或本地文件名），并自动同步关联订阅。"""
    row = db.get(IconLibraryItem, item_id)
    if not row or (row.user_id is not None and row.user_id != user.id) or (row.user_id is None and not user.is_admin):
        raise HTTPException(404, "图标不存在或无权修改")

    old_name = row.name
    old_slug = row.slug
    old_icon_url = row.icon_url
    old_lib_url = f"/api/icons/library/{old_slug}.png"

    new_name = payload.name.strip() if payload.name is not None else old_name
    if not new_name:
        raise HTTPException(400, "名称不能为空")

    new_slug = old_slug
    new_icon_url = old_icon_url

    if payload.slug is not None and payload.slug.strip() and payload.slug.strip() != old_slug:
        new_slug = _sanitize_slug(payload.slug)
        conflict = db.scalar(
            select(IconLibraryItem).where(
                IconLibraryItem.slug == new_slug, IconLibraryItem.id != row.id
            )
        )
        if conflict:
            raise HTTPException(409, f"图标标识「{new_slug}」已存在")
        if old_icon_url == old_lib_url:
            new_icon_url = f"/api/icons/library/{new_slug}.png"

    cur_local = _local_filename_of(new_icon_url)
    if (
        payload.local_filename is not None
        and payload.local_filename.strip()
        and cur_local
        and payload.local_filename.strip() != cur_local
    ):
        new_icon_url = _rename_local_file(new_icon_url, payload.local_filename)

    row.name = new_name[:128]
    row.slug = new_slug
    row.icon_url = new_icon_url[:512]

    old_urls = {old_icon_url}
    if new_slug != old_slug:
        old_urls.add(old_lib_url)
    sync_owner = None if row.user_id is None else row.user_id
    updated_subs = _sync_subscription_icons(db, old_urls, row.icon_url, sync_owner)
    db.commit()

    activity.log(
        "icon.rename",
        f"重命名图标「{old_name}」→「{row.name}」"
        + (f"（同步 {updated_subs} 个订阅）" if updated_subs else ""),
        user=user,
    )
    return {**_item_out(row, user), "updated_subscriptions": updated_subs}


@router.delete("/manage/{item_id}")
def delete_library_item(item_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    row = db.get(IconLibraryItem, item_id)
    if not row or (row.user_id is not None and row.user_id != user.id) or (row.user_id is None and not user.is_admin):
        raise HTTPException(404, "图标不存在或无权删除")
    name = row.name
    old_icon_url = row.icon_url
    db.delete(row)
    db.commit()
    _cleanup_orphan_upload(db, old_icon_url)
    activity.log("icon.delete", f"删除图标「{name}」", user=user, level="warn")
    return {"ok": True}


@router.get("/library/{slug}")
def library_icon(slug: str):
    """返回商家图标：自定义地址 → 内置品牌图标 → 本地缓存 → 联网下载。"""
    safe = re.sub(r"[^A-Za-z0-9_.\-]", "", slug)
    if not safe.endswith(".png"):
        safe += ".png"
    db_row = None
    if database.SessionLocal is not None:
        db = database.SessionLocal()
        try:
            db_row = db.scalar(
                select(IconLibraryItem).where(IconLibraryItem.slug == safe.removesuffix(".png"))
            )
        finally:
            db.close()
    if (
        db_row
        and db_row.icon_url.startswith(("/static/", "http://", "https://"))
        and not db_row.icon_url.startswith("/api/icons/library/")
    ):
        return RedirectResponse(db_row.icon_url)

    candidates = [safe]
    if db_row and db_row.domain:
        domain_file = f"{icon_library._slug(db_row.domain)}.png"
        if domain_file not in candidates:
            candidates.append(domain_file)

    for cand in candidates:
        vector = cand.removesuffix(".png") + ".svg"
        for directory in BUNDLED_DIRS:
            found = _contained(directory, vector)
            if found:
                return FileResponse(found, media_type="image/svg+xml", headers=SVG_IMAGE_HEADERS)
            found = _contained(directory, cand)
            if found:
                return FileResponse(found)

    for cand in candidates:
        cached = _contained(LIBRARY_DIR, cand)
        if cached:
            return FileResponse(cached)

    domain = (db_row.domain if db_row else None) or icon_library.domain_for_slug(safe)
    if not domain:
        raise HTTPException(404, "未知图标")

    display_name = db_row.name if db_row else None
    if not display_name:
        entry = next((e for e in icon_library.manifest() if e["domain"] == domain), None)
        display_name = entry["name"] if entry else domain
    placeholder = Response(
        content=placeholder_svg(display_name),
        media_type="image/svg+xml",
        headers={**SVG_IMAGE_HEADERS, "Cache-Control": "public, max-age=86400"},
    )

    failed_at = _failed.get(safe)
    if failed_at is not None and time.monotonic() - failed_at < FAILURE_TTL:
        return placeholder

    # 联网抓取（大陆环境可能不可达，因此超时 4s 且失败 6 小时内不再重试）
    try:
        content = _fetch_favicon(domain)
    except Exception:  # noqa: BLE001
        _failed[safe] = time.monotonic()
        return placeholder

    _failed.pop(safe, None)
    os.makedirs(LIBRARY_DIR, exist_ok=True)
    with open(os.path.join(LIBRARY_DIR, safe), "wb") as f:
        f.write(content)
    return Response(content=content, media_type="image/png")
