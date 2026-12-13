from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from instagrapi import Client
from instagrapi.exceptions import ChallengeRequired
import time
import random
import threading
import re

app = FastAPI(title="Instagram Bot API")

# Hesap havuzu: {username: Client}
pool: dict[str, Client] = {}


class AccountRequest(BaseModel):
    username: str
    password: str


class LinkRequest(BaseModel):
    link: str


class CommentLinkRequest(BaseModel):
    link: str
    comments: list[str]


def extract_shortcode(link: str) -> str:
    m = re.search(r"instagram\.com/(?:p|reel)/([A-Za-z0-9_-]+)", link)
    if not m:
        raise HTTPException(400, "Geçersiz post linki")
    return m.group(1)


def extract_username_from_link(link: str) -> str:
    m = re.search(r"instagram\.com/([A-Za-z0-9_.]+)", link)
    if not m:
        raise HTTPException(400, "Geçersiz profil linki")
    return m.group(1)


# ========== HESAP HAVUZU ==========

@app.post("/pool/add")
def pool_add(req: AccountRequest):
    if req.username in pool:
        raise HTTPException(400, "Bu hesap zaten havuzda")
    cl = Client()
    cl.delay_range = [2, 5]
    try:
        cl.login(req.username, req.password)
        pool[req.username] = cl
        return {"status": "ok", "message": f"{req.username} eklendi", "pool_size": len(pool)}
    except ChallengeRequired:
        raise HTTPException(403, "Instagram doğrulama istiyor. Tarayıcıdan giriş yapıp tekrar deneyin.")
    except Exception as e:
        raise HTTPException(400, str(e))


@app.post("/pool/remove")
def pool_remove(req: AccountRequest):
    cl = pool.pop(req.username, None)
    if cl:
        try:
            cl.logout()
        except Exception:
            pass
        return {"status": "ok", "message": f"{req.username} çıkarıldı"}
    raise HTTPException(404, "Hesap havuzda bulunamadı")


@app.get("/pool/list")
def pool_list():
    accounts = []
    for username, cl in pool.items():
        try:
            info = cl.account_info()
            accounts.append({
                "username": username,
                "full_name": info.full_name,
                "followers": info.follower_count,
                "following": info.following_count,
                "pic": str(info.profile_pic_url),
            })
        except Exception:
            accounts.append({"username": username, "full_name": "?", "followers": 0, "following": 0, "pic": ""})
    return {"accounts": accounts, "total": len(accounts)}


# ========== GÖREV TAKİBİ ==========
tasks: dict[str, dict] = {}


@app.get("/task/{task_id}")
def task_status(task_id: str):
    t = tasks.get(task_id)
    if not t:
        raise HTTPException(404, "Görev bulunamadı")
    return t


@app.post("/task/{task_id}/cancel")
def task_cancel(task_id: str):
    t = tasks.get(task_id)
    if not t:
        raise HTTPException(404, "Görev bulunamadı")
    t["cancel"] = True
    return {"status": "iptal ediliyor"}


# ========== BEĞENİ ==========

def _like_worker(task_id: str, shortcode: str):
    task = tasks[task_id]
    for i, (username, cl) in enumerate(list(pool.items())):
        if task.get("cancel"):
            break
        try:
            media_id = cl.media_pk_from_code(shortcode)
            cl.media_like(media_id)
            task["done_accounts"].append(username)
        except Exception as e:
            task["failed_accounts"].append({"username": username, "error": str(e)})
        task["progress"] = i + 1
        time.sleep(random.uniform(3, 8))
    task["status"] = "done"


@app.post("/like")
def auto_like(req: LinkRequest):
    if not pool:
        raise HTTPException(400, "Havuzda hesap yok")
    shortcode = extract_shortcode(req.link)
    task_id = f"like_{int(time.time())}"
    tasks[task_id] = {
        "type": "like",
        "status": "running",
        "progress": 0,
        "total": len(pool),
        "done_accounts": [],
        "failed_accounts": [],
    }
    threading.Thread(target=_like_worker, args=(task_id, shortcode), daemon=True).start()
    return {"status": "started", "task_id": task_id, "total": len(pool)}


# ========== TAKİP ==========

def _follow_worker(task_id: str, target_username: str):
    task = tasks[task_id]
    target_user_id = None
    for i, (username, cl) in enumerate(list(pool.items())):
        if task.get("cancel"):
            break
        try:
            if target_user_id is None:
                target_user_id = cl.user_id_from_username(target_username)
            cl.user_follow(target_user_id)
            task["done_accounts"].append(username)
        except Exception as e:
            task["failed_accounts"].append({"username": username, "error": str(e)})
        task["progress"] = i + 1
        time.sleep(random.uniform(5, 15))
    task["status"] = "done"


@app.post("/follow")
def auto_follow(req: LinkRequest):
    if not pool:
        raise HTTPException(400, "Havuzda hesap yok")
    target = extract_username_from_link(req.link)
    task_id = f"follow_{int(time.time())}"
    tasks[task_id] = {
        "type": "follow",
        "status": "running",
        "progress": 0,
        "total": len(pool),
        "done_accounts": [],
        "failed_accounts": [],
    }
    threading.Thread(target=_follow_worker, args=(task_id, target), daemon=True).start()
    return {"status": "started", "task_id": task_id, "total": len(pool)}


# ========== YORUM ==========

def _comment_worker(task_id: str, shortcode: str, comments: list[str]):
    task = tasks[task_id]
    for i, (username, cl) in enumerate(list(pool.items())):
        if task.get("cancel"):
            break
        try:
            media_id = cl.media_pk_from_code(shortcode)
            text = random.choice(comments)
            cl.media_comment(media_id, text)
            task["done_accounts"].append({"username": username, "comment": text})
        except Exception as e:
            task["failed_accounts"].append({"username": username, "error": str(e)})
        task["progress"] = i + 1
        time.sleep(random.uniform(5, 15))
    task["status"] = "done"


@app.post("/comment")
def auto_comment(req: CommentLinkRequest):
    if not pool:
        raise HTTPException(400, "Havuzda hesap yok")
    if not req.comments:
        raise HTTPException(400, "En az bir yorum yazın")
    shortcode = extract_shortcode(req.link)
    task_id = f"comment_{int(time.time())}"
    tasks[task_id] = {
        "type": "comment",
        "status": "running",
        "progress": 0,
        "total": len(pool),
        "done_accounts": [],
        "failed_accounts": [],
    }
    threading.Thread(target=_comment_worker, args=(task_id, shortcode, req.comments), daemon=True).start()
    return {"status": "started", "task_id": task_id, "total": len(pool)}
