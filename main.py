from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from instagrapi import Client
from instagrapi.exceptions import ChallengeRequired
import time
import random
import threading
import re

app = FastAPI(title="Instagram Bot API")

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
        raise HTTPException(400, "Gecersiz post linki")
    return m.group(1)


def extract_username_from_link(link: str) -> str:
    m = re.search(r"instagram\.com/([A-Za-z0-9_.]+)", link)
    if not m:
        raise HTTPException(400, "Gecersiz profil linki")
    return m.group(1)


@app.post("/pool/add")
def pool_add(req: AccountRequest):
    if req.username in pool:
        raise HTTPException(400, "Bu hesap zaten havuzda")
    cl = Client()
    cl.delay_range = [2, 5]
    try:
        cl.login(req.username, req.password)
    except ChallengeRequired:
        try:
            cl.challenge_resolve_auto(req.username)
            cl.login(req.username, req.password)
        except Exception:
            raise HTTPException(403, "Instagram dogrulama kodu istiyor. Once telefondan Instagram'a giris yap, dogrulamayi gec, sonra tekrar dene.")
    except Exception as e:
        raise HTTPException(400, str(e))
    pool[req.username] = cl
    return {"status": "ok", "message": f"{req.username} eklendi", "pool_size": len(pool)}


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
            accounts.append({"username": username, "followers": info.follower_count, "following": info.following_count})
        except Exception:
            accounts.append({"username": username, "followers": 0, "following": 0})
    return {"accounts": accounts, "total": len(accounts)}


tasks = {}


@app.get("/task/{task_id}")
def task_status(task_id: str):
    t = tasks.get(task_id)
    if not t:
        raise HTTPException(404, "Task bulunamadi")
    return t


@app.post("/task/{task_id}/cancel")
def task_cancel(task_id: str):
    t = tasks.get(task_id)
    if not t:
        raise HTTPException(404, "Task bulunamadi")
    t["cancelled"] = True
    return {"status": "ok"}


def run_task(task_id, func, accounts_dict, *args):
    tasks[task_id] = {"status": "running", "progress": 0, "total": len(accounts_dict), "results": [], "cancelled": False}
    for i, (username, cl) in enumerate(accounts_dict.items()):
        if tasks[task_id].get("cancelled"):
            tasks[task_id]["status"] = "cancelled"
            return
        try:
            result = func(cl, *args)
            tasks[task_id]["results"].append({"username": username, "status": "ok", "detail": str(result)})
        except Exception as e:
            tasks[task_id]["results"].append({"username": username, "status": "error", "detail": str(e)})
        tasks[task_id]["progress"] = i + 1
        time.sleep(random.randint(3, 8))
    tasks[task_id]["status"] = "done"


@app.post("/like")
def auto_like(req: LinkRequest):
    if not pool:
        raise HTTPException(400, "Havuzda hesap yok")
    shortcode = extract_shortcode(req.link)
    task_id = f"like_{shortcode}_{int(time.time())}"
    def do_like(cl):
        media_id = cl.media_pk_from_code(shortcode)
        return cl.media_like(media_id)
    t = threading.Thread(target=run_task, args=(task_id, do_like, dict(pool)))
    t.start()
    return {"task_id": task_id, "total": len(pool)}


@app.post("/follow")
def auto_follow(req: LinkRequest):
    if not pool:
        raise HTTPException(400, "Havuzda hesap yok")
    target = extract_username_from_link(req.link)
    task_id = f"follow_{target}_{int(time.time())}"
    def do_follow(cl):
        user_id = cl.user_id_from_username(target)
        return cl.user_follow(user_id)
    t = threading.Thread(target=run_task, args=(task_id, do_follow, dict(pool)))
    t.start()
    return {"task_id": task_id, "total": len(pool)}


@app.post("/comment")
def auto_comment(req: CommentLinkRequest):
    if not pool:
        raise HTTPException(400, "Havuzda hesap yok")
    if not req.comments:
        raise HTTPException(400, "Yorum listesi bos")
    shortcode = extract_shortcode(req.link)
    task_id = f"comment_{shortcode}_{int(time.time())}"
    def do_comment(cl):
        media_id = cl.media_pk_from_code(shortcode)
        text = random.choice(req.comments)
        return cl.media_comment(media_id, text)
    t = threading.Thread(target=run_task, args=(task_id, do_comment, dict(pool)))
    t.start()
    return {"task_id": task_id, "total": len(pool)}
