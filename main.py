from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from instagrapi import Client
from instagrapi.exceptions import ChallengeRequired
import time
import random
import threading
import re
import uuid

app = FastAPI(title="Instagram Bot API")

pool: dict[str, Client] = {}
pending_challenges: dict[str, dict] = {}


class AccountRequest(BaseModel):
    username: str
    password: str


class ChallengeRequest(BaseModel):
    username: str
    code: str


class LinkRequest(BaseModel):
    link: str


class CommentLinkRequest(BaseModel):
    link: str
    comments: list[str]


def extract_shortcode(link: str) -> str:
    m = re.search(r"instagram\.com/(?:p|reel)/([A-Za-z0-9_-]+)", link)
    if not m:
        raise HTTPException(400, "Gecersiz post linki")
    return m.group(1)


def extract_username_from_link(link: str) -> str:
    m = re.search(r"instagram\.com/([A-Za-z0-9_.]+)", link)
    if not m:
        raise HTTPException(400, "Gecersiz profil linki")
    return m.group(1)


def create_client():
    cl = Client()
    cl.delay_range = [2, 5]
    cl.set_locale("tr_TR")
    cl.set_country_code(90)
    cl.set_timezone_offset(10800)
    cl.set_device({
        "app_version": "352.0.0.17.98",
        "android_version": 34,
        "android_release": "14",
        "dpi": "480dpi",
        "resolution": "1080x2400",
        "manufacturer": "Samsung",
        "device": "dm3q",
        "model": "SM-S926B",
        "cpu": "qcom",
        "version_code": "556131406",
    })
    cl.set_user_agent(
        "Instagram 352.0.0.17.98 Android (34/14; 480dpi; 1080x2400; "
        "Samsung; SM-S926B; dm3q; qcom; tr_TR; 556131406)"
    )
    return cl


@app.post("/pool/add")
def pool_add(req: AccountRequest):
    if req.username in pool:
        raise HTTPException(400, "Bu hesap zaten havuzda")
    cl = create_client()
    try:
        cl.login(req.username, req.password)
    except ChallengeRequired:
        contact = ""
        method = ""
        try:
            cl.challenge_code_handler = lambda u, c: ""
            api_path = cl.last_json.get("challenge", {}).get("api_path", "")
            if api_path:
                resp = cl.private.get(f"https://i.instagram.com/api/v1{api_path}?choice=1")
                challenge_data = resp.json()
                step_data = challenge_data.get("step_data", {})
                contact = step_data.get("contact_point", "")
                method = challenge_data.get("step_name", "")
                cl.last_json = challenge_data
        except Exception:
            pass
        pending_challenges[req.username] = {"client": cl, "password": req.password}
        msg = "Instagram dogrulama kodu gonderdi."
        if contact:
            msg += f" Kod suna gitti: {contact}"
        return {"status": "challenge", "message": msg, "contact": contact, "method": method}
    except Exception as e:
        raise HTTPException(400, str(e))
    pool[req.username] = cl
    return {"status": "ok", "message": f"{req.username} eklendi", "pool_size": len(pool)}


@app.post("/pool/challenge")
def pool_challenge(req: ChallengeRequest):
    pending = pending_challenges.get(req.username)
    if not pending:
        raise HTTPException(404, "Bu hesap icin bekleyen dogrulama yok.")
    cl = pending["client"]
    try:
        cl.challenge_code_handler = lambda username, choice: req.code
        cl.challenge_resolve(cl.last_json)
        cl.login(req.username, pending["password"])
        pool[req.username] = cl
        del pending_challenges[req.username]
        return {"status": "ok", "message": f"{req.username} eklendi", "pool_size": len(pool)}
    except Exception as e:
        del pending_challenges[req.username]
        raise HTTPException(400, f"Dogrulama basarisiz: {str(e)}")


@app.post("/pool/remove")
def pool_remove(req: AccountRequest):
    cl = pool.pop(req.username, None)
    if cl:
        try:
            cl.logout()
        except Exception:
            pass
        return {"status": "ok", "message": f"{req.username} cikarildi"}
    raise HTTPException(404, "Hesap havuzda bulunamadi")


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


tasks: dict[str, dict] = {}


@app.get("/task/{task_id}")
def task_status(task_id: str):
    t = tasks.get(task_id)
    if not t:
        raise HTTPException(404, "Gorev bulunamadi")
    return t


@app.post("/task/{task_id}/cancel")
def task_cancel(task_id: str):
    t = tasks.get(task_id)
    if not t:
        raise HTTPException(404, "Gorev bulunamadi")
    t["cancel"] = True
    return {"status": "iptal ediliyor"}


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
        raise HTTPException(400, "En az bir yorum yazin")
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
