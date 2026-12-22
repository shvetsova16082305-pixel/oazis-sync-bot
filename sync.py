"""
OazisSyncBot: переносит новые материалы из «Объекты Горные кластеры»
в «Алтай обьекты» по совпадению проекта в названии топика.

Запуск: BOT_TOKEN=... python sync.py        (DRY_RUN=1 — только показать, ничего не отправлять)
Работает по расписанию в GitHub Actions; состояние хранится в state.json.
"""
import hashlib, json, os, re, sys, time, urllib.request, urllib.error
import autoupdate
import clock
import minlot

MINLOT_EVERY = 6 * 3600  # как часто сверять минимальные лоты с шахматками


def maybe_minlot():
    site = CFG.get("site") or {}
    if DRY or not site.get("firebase") or time.time() - STATE.get("minlot_at", 0) < MINLOT_EVERY:
        return
    STATE["minlot_at"] = int(time.time())
    minlot.run_all(site["firebase"], autoupdate._req, log)


def chess_from_chat(project, msg):
    """Новая xlsx-шахматка Cosmos в чате -> сразу пересчитать минимальный лот."""
    doc = msg.get("document") or {}
    name = (doc.get("file_name") or "").lower()
    site = CFG.get("site") or {}
    if project != "Бирюзовая Катунь" or "шахмат" not in name or not name.endswith(".xlsx") or not site.get("firebase"):
        return
    try:
        f = api("getFile", file_id=doc["file_id"])
        path = f["result"]["file_path"]
        data = urllib.request.urlopen(f"https://api.telegram.org/file/bot{TOKEN}/{path}", timeout=60).read()
        res = minlot.cosmos_xlsx(data)
        if res:
            s = str(msg["chat"]["id"])
            res["url"] = f"https://t.me/c/{s[4:]}/{msg['message_id']}" if s.startswith("-100") else ""
            if minlot.write(site["firebase"], autoupdate._req, "katun", res, "шахматка из чата"):
                log(f"сайт: мин. лот Cosmos → {minlot.fmt(res['price'])}")
    except Exception as e:
        log(f"сайт: шахматка Cosmos не прочиталась ({type(e).__name__})")
from datetime import datetime, timezone, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
CFG = json.load(open(os.path.join(HERE, "config.json"), encoding="utf-8"))
# site.json (шифруется в site.enc) — настройки сайта методички и дополнительные чаты/проекты.
# Лежит отдельно от config.json, чтобы работающий бот не затёр его своим сохранением.
_SITE = os.path.join(HERE, "site.json")
if os.path.exists(_SITE):
    _s = json.load(open(_SITE, encoding="utf-8"))
    CFG["projects"] = _s.get("projects_first", []) + CFG["projects"]
    CFG.setdefault("source_chats", {}).update(_s.get("source_chats", {}))
    CFG["feed_only"] = _s.get("feed_only", [])
    CFG["feed_only_chats"] = _s.get("feed_only_chats", [])
    CFG["multi_project_chats"] = _s.get("multi_project_chats", [])
    CFG["chat_alt_projects"] = _s.get("chat_alt_projects", {})
    # проекты, которые переносим не в «Алтай обьекты», а в другой чат (Шерегеш → «Алтернатива Алтая»):
    # {"Шермонт": {"chat": -100..., "thread": 4, "name": "Алтернатива Алтая"}}
    CFG["alt_targets"] = _s.get("alt_targets", {})
    CFG["site"] = _s.get("site", {})
STATE_PATH = os.path.join(HERE, "state.json")
STATE = json.load(open(STATE_PATH, encoding="utf-8"))
TOKEN = os.environ["BOT_TOKEN"].strip()
DRY = os.environ.get("DRY_RUN") == "1"
PUBLIC = os.environ.get("PUBLIC_LOG") == "1"      # в открытом репозитории не печатаем названия
LOOP_MINUTES = float(os.environ.get("LOOP_MINUTES", "0"))  # >0: работать без перерывов N минут
SAVE_EVERY = 30 * 60
SRC, DST = CFG["source_chat_id"], CFG["target_chat_id"]
MSK = timezone(timedelta(hours=3))
CONTENT_KEYS = ("text", "photo", "video", "document", "audio", "voice",
                "video_note", "animation", "location", "venue", "contact")

sys.stdout.reconfigure(encoding="utf-8")


def api(method, **params):
    data = json.dumps(params).encode("utf-8")
    for attempt in range(5):
        req = urllib.request.Request(f"https://api.telegram.org/bot{TOKEN}/{method}",
                                     data=data, headers={"Content-Type": "application/json"})
        try:
            return json.loads(urllib.request.urlopen(req, timeout=70).read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            body = json.loads(e.read().decode("utf-8") or "{}")
            wait = body.get("parameters", {}).get("retry_after")
            if e.code == 429 and wait:
                time.sleep(wait + 1)
                continue
            return body
        except Exception as e:  # сеть
            if attempt == 4:
                raise
            time.sleep(3)


def log(text):
    stamp = datetime.now(MSK).strftime("%d.%m %H:%M")
    if not PUBLIC:
        print(f"[{stamp}] {text}")
    STATE["log"] = (STATE["log"] + [f"{stamp} {text}"])[-200:]


def norm(s):
    return re.sub(r"\s+", " ", (s or "").lower().replace("ё", "е")).strip()


def projects():
    return CFG["projects"] + STATE["extra_projects"]


def project_of(topic_name):
    n = norm(topic_name)
    for p in projects():
        if any(norm(k) in n for k in p["kw"]):
            return p["name"]
    return None


def projects_named(text):
    n = norm(text)
    return {p["name"] for p in projects() if any(norm(k) in n for k in p["kw"])}


def target_thread(project):
    for tid, name in STATE["target_topics"].items():
        if project_of(name) == project:
            return int(tid)
    return None


def clean_title(name):
    s = re.sub(r"\(.*?\)", " ", name)
    s = re.sub(r"(?i)\b(жк|кп|скоро)\b|алтай\w*", " ", s)
    return re.sub(r"\s+", " ", s).strip(" -–—,.") or name


def learn_topics(msg, store):
    """Запоминаем номер и название топика из любого сообщения."""
    tid = msg.get("message_thread_id")
    if msg.get("forum_topic_created"):
        store[str(msg.get("message_thread_id") or msg["message_id"])] = msg["forum_topic_created"]["name"]
    if msg.get("forum_topic_edited", {}).get("name") and tid:
        store[str(tid)] = msg["forum_topic_edited"]["name"]
    root = msg.get("reply_to_message") or {}
    if tid and root.get("message_id") == tid and root.get("forum_topic_created"):
        store[str(tid)] = root["forum_topic_created"]["name"]


def is_noise(msg, min_len=None):
    if not any(k in msg for k in CONTENT_KEYS):
        return True  # служебные: вступил, закрепил, создан топик, стикер, опрос
    if "text" in msg:
        has_link = any(e["type"] in ("url", "text_link") for e in msg.get("entities", []))
        if not has_link and len(msg["text"].strip()) < (min_len or CFG["min_text_length"]):
            return True  # «@anisi_7», «Это кто-то сделал?» и т.п.
    return False


def resolve(src_thread):
    """-> (project, target_thread | None) или (None, причина)"""
    name = STATE["source_topics"].get(str(src_thread))
    if not name:
        return None, f"топик #{src_thread} ещё неизвестен"
    if norm(name) in [norm(x) for x in CFG["skip_topics"]]:
        return None, f"«{name}» не переносим"
    proj = project_of(name)
    if not proj and CFG["auto_create_if_name_contains"] in norm(name):
        title = clean_title(name)
        proj = title
        STATE["extra_projects"].append({"name": title, "kw": [norm(title)]})
        if not DRY:
            r = api("createForumTopic", chat_id=DST, name=title)
            if r.get("ok"):
                STATE["target_topics"][str(r["result"]["message_thread_id"])] = title
                log(f"создан новый топик «{title}» в Алтай обьекты")
    if not proj:
        return None, f"«{name}» — проект не найден в списке"
    return proj, target_thread(proj)


# ---------- защита от дублей ----------
# Застройщик часто шлёт одно и то же в несколько чатов (Oazis и Алтазия). В топик и на сайт идёт первая копия.
SEEN_FILE_DAYS = 30   # тот же файл/фото/видео по проекту считаем дублем 30 дней
SEEN_TEXT_DAYS = 3    # тот же текст — 3 дня: застройщик может повторить объявление позже осознанно
MSG_MARKS = {}        # (чат, id сообщения) -> отметки, чтобы снять их, если копирование не удалось
SKIPPED = {}          # (откуда, проект) -> сколько дублей пропущено за цикл


def fingerprints(msg):
    """Отпечатки сообщения: одинаковы у пересланного и у заново загруженного файла."""
    out = []
    for kind in ("document", "video", "audio", "voice", "video_note", "animation"):
        f = msg.get(kind)
        if f:
            out.append(f"id:{f.get('file_unique_id')}")
            if f.get("file_size"):
                out.append(f"{kind}:{norm(f.get('file_name', ''))}:{f['file_size']}:{f.get('duration', '')}")
    if msg.get("photo"):
        f = msg["photo"][-1]
        out.append(f"id:{f.get('file_unique_id')}")
        if f.get("file_size"):
            out.append(f"photo:{f.get('width')}x{f.get('height')}:{f['file_size']}")
    if out:
        days = SEEN_FILE_DAYS
    elif msg.get("text"):
        out.append("text:" + re.sub(r"[^\wа-я]+", "", norm(msg["text"])))
        days = SEEN_TEXT_DAYS
    else:
        return [], 0
    return [hashlib.sha1(x.encode("utf-8")).hexdigest()[:16] for x in out], days


def remember(project, msg):
    marks, days = fingerprints(msg)
    box = STATE.setdefault("seen", {}).setdefault(project, {})
    until = int(time.time() + days * 86400)
    for m in marks:
        box[m] = max(box.get(m, 0), until)
    return marks


def is_duplicate(project, msg, src_name):
    """True — такое по проекту уже было. Иначе запоминаем и пропускаем дальше."""
    marks, _ = fingerprints(msg)
    box = STATE.setdefault("seen", {}).get(project, {})
    now = time.time()
    if any(box.get(m, 0) > now for m in marks):
        key = (src_name, project)
        SKIPPED[key] = SKIPPED.get(key, 0) + 1
        return True
    MSG_MARKS[(msg["chat"]["id"], msg["message_id"])] = (project, remember(project, msg))
    return False


def forget(from_chat, ids):
    """Копирование не удалось: снимаем отметки, чтобы файл мог прийти из другого чата."""
    for i in ids:
        project, marks = MSG_MARKS.pop((from_chat, i), (None, []))
        for m in marks:
            STATE.get("seen", {}).get(project, {}).pop(m, None)


def prune_seen():
    now = time.time()
    seen = STATE.setdefault("seen", {})
    for project in list(seen):
        seen[project] = {m: t for m, t in seen[project].items() if t > now}
        if not seen[project]:
            del seen[project]


def copy(ids, thread, project, src_name, from_chat=None, dest=None):
    ids = sorted(set(ids))
    from_chat = from_chat or SRC
    dest = dest or DST
    where = "" if dest == DST else f" [{(CFG['alt_targets'].get(project) or {}).get('name', dest)}]"
    if DRY:
        log(f"[тест] {len(ids)} сообщ. «{src_name}» → «{project}»{where} (#{thread})")
        return True
    for i in range(0, len(ids), 100):
        params = dict(chat_id=dest, from_chat_id=from_chat, message_ids=ids[i:i + 100])
        if thread:
            params["message_thread_id"] = thread
        r = api("copyMessages", **params)
        if r.get("ok") and len(r.get("result") or []) == len(ids[i:i + 100]):
            fix_links_after_copy(from_chat, ids[i:i + 100], [x["message_id"] for x in r["result"]], dest)
        if not r.get("ok"):
            desc = r.get("description", "")
            log(f"ошибка копирования в «{project}»: {desc}")
            if "thread not found" not in desc.lower():
                forget(from_chat, ids[i:i + 100])
            if "thread not found" in desc.lower() and dest == DST:
                STATE["target_topics"].pop(str(thread), None)
                return False
            return True  # сообщение удалено и т.п. — не повторяем
        time.sleep(1.5)
    log(f"перенесено {len(ids)} сообщ. «{src_name}» → «{project}»{where}")
    return True


def fetch(poll):
    r = api("getUpdates", offset=STATE["last_update_id"] + 1, timeout=poll,
            allowed_updates=["message", "edited_message"])
    if not r.get("ok"):
        log(f"getUpdates: {r.get('description')}")
        time.sleep(10)
        return []
    ups = r["result"]
    if ups and poll:
        time.sleep(4)  # альбом приходит пачкой — дождёмся остальных частей
        more = api("getUpdates", offset=ups[-1]["update_id"] + 1, timeout=0,
                   allowed_updates=["message", "edited_message"])
        ups += more.get("result", [])
    return ups


IMPORTANT = re.compile(r"цен|прайс|стоимост|комисс|вознагр|кв\b|акци|скидк|шахмат|фиксац|рассроч|ипотек|"
                       r"бронир|старт продаж|отдел продаж|\+7|8 ?\(?9\d\d", re.I)


def fb_put(path, data, method="PATCH"):
    """Пишем в общую базу сайта методички. Ошибки базы не должны ломать пересылку."""
    site = CFG.get("site") or {}
    if not site.get("firebase") or DRY:
        return
    try:
        req = urllib.request.Request(f"{site['firebase']}{path}.json", method=method,
                                     data=json.dumps(data, ensure_ascii=False).encode("utf-8"),
                                     headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=20).read()
    except Exception as e:
        log(f"сайт: не записалось ({type(e).__name__})")


# Ссылки в чаты Oazis брокерам не открываются: после копирования в «Алтай обьекты» меняем их на копию.
LINKFIX = {}  # (chat_id, message_id) -> (site_id, feed_key, old_link)


def fix_links_after_copy(from_chat, src_ids, new_ids, dest=None):
    """Заменяем на сайте ссылку на сообщение в чате Oazis ссылкой на его копию в «Алтай обьекты»."""
    site = CFG.get("site") or {}
    if not site.get("firebase") or DRY:
        return
    dst = str(dest or DST)
    for sid, nid in zip(src_ids, new_ids):
        fx = LINKFIX.pop((str(from_chat), sid), None)
        if not fx or not dst.startswith("-100"):
            continue
        site_id, key, old = fx
        new = f"https://t.me/c/{dst[4:]}/{nid}"
        try:
            obj = autoupdate._req(site["firebase"], f"/objects/{site_id}")
            if obj and old in json.dumps(obj, ensure_ascii=False):
                obj = json.loads(json.dumps(obj, ensure_ascii=False).replace(f'"{old}"', f'"{new}"'))
                autoupdate._req(site["firebase"], f"/objects/{site_id}", "PUT", obj)
            fb_put(f"/feed/{site_id}/{key}/link", new, method="PUT")
        except Exception as e:
            log(f"сайт: ссылка на копию не записалась ({type(e).__name__})")


def push_feed(project, msg, where, from_target=False):
    """Новое сообщение из чата застройщика -> лента «Новое из чатов» на странице объекта."""
    oazis = bool(re.search(r"oazis|оазис", where, re.I))
    if oazis:
        where = "чат застройщика"  # внутренние чаты Oazis на сайте не называем
    site_id = (CFG.get("site") or {}).get("ids", {}).get(project)
    if not site_id:
        return
    chat = msg["chat"]["id"]
    doc = msg.get("document") or {}
    text = (msg.get("text") or msg.get("caption") or "").strip()
    kind = ("file" if doc else "photo" if "photo" in msg else "video" if "video" in msg else "text")
    if msg.get("media_group_id"):
        kind = "album" if kind == "photo" else kind
    key = f"{abs(chat)}_{msg.get('media_group_id') or msg['message_id']}"
    s = str(chat)
    link = f"https://t.me/c/{s[4:]}/{msg['message_id']}" if s.startswith("-100") else ""
    if oazis and link:
        feed_only = (project in CFG.get("feed_only", []) or s in CFG.get("feed_only_chats", [])) \
            and project not in CFG.get("alt_targets", {})
        if feed_only:
            link = ""  # в «Алтай обьекты» не копируется — ссылку, которая брокеру не откроется, не ставим
        else:
            LINKFIX[(s, msg["message_id"])] = (site_id, key, link)
    sender = msg.get("from") or {}
    item = {"t": msg["date"] * 1000, "chat": where, "kind": kind, "link": link,
            "from": " ".join(x for x in (sender.get("first_name"), sender.get("last_name")) if x)}
    if text:
        item["text"] = text[:2500]
        item["important"] = bool(IMPORTANT.search(text))
    if doc.get("file_name"):
        item["file"] = doc["file_name"]
        item["important"] = True
    fb_put(f"/feed/{site_id}/{key}", item)
    fb_put(f"/last/{site_id}", item["t"], method="PUT")
    chess_from_chat(project, msg)
    # раскладываем по разделам карточки (цена, комиссия, оплата, фиксация, файлы, ОП)
    try:
        generic = {"горный", "манжерок", "алтай"}  # встречаются в «Горный Алтай» и т.п.
        own = [norm(k) for p in projects() if p["name"] == project for k in p["kw"]] + [norm(project)]
        other = [norm(k) for p in projects() if p["name"] != project for k in p["kw"]
                 if norm(k) not in generic and not any(norm(k) in o or o in norm(k) for o in own)]
        multi = str(msg["chat"]["id"]) in CFG.get("multi_project_chats", [])
        changed = autoupdate.apply(CFG["site"]["firebase"], site_id, msg, where, link, from_target, own, other, multi)
        if changed:
            fb_put(f"/feed/{site_id}/{key}", {"applied": changed})
            log(f"сайт: «{project}» — обновлено: {', '.join(changed)}")
    except Exception as e:
        log(f"сайт: автообновление не прошло ({type(e).__name__})")


def cycle(poll=0):
    maybe_minlot()
    updates = fetch(poll)
    feed_only = set(CFG.get("feed_only", []))

    batches = []  # [(project, src_name, from_chat, [ids])]
    for u in updates:
        msg = u.get("message")
        if not msg:
            continue
        chat = msg["chat"]["id"]
        if chat == DST:
            learn_topics(msg, STATE["target_topics"])
            # то, что брокеры сами пишут в топики «Алтай обьекты», тоже попадает на сайт
            tid = msg.get("message_thread_id") if msg.get("is_topic_message") else None
            proj = project_of(STATE["target_topics"].get(str(tid), "")) if tid else None
            if proj and not (msg.get("from") or {}).get("is_bot") and not is_noise(msg):
                push_feed(proj, msg, "Алтай обьекты", from_target=True)
                remember(proj, msg)  # уже лежит в топике — из чатов застройщика второй раз не несём
            continue
        if str(chat) in {str(t.get("chat")) for t in CFG["alt_targets"].values()}:
            continue  # чат, куда мы сами переносим (Алтернатива Алтая) — источником не считаем
        if chat != SRC:
            # отдельный чат с застройщиком: проект — по config.source_chats или по названию чата
            title = msg["chat"].get("title", "")
            proj = CFG.get("source_chats", {}).get(str(chat)) or project_of(title)
            # застройщик ведёт несколько проектов в одном чате (Карлуу + Умун): смотрим на имя файла
            fname = (msg.get("document") or {}).get("file_name", "")
            if fname and project_of(fname):
                proj = project_of(fname)
            # один застройщик — несколько объектов в чате (УГМК: Кедровый + Шермонт): смотрим на текст
            body = msg.get("text") or msg.get("caption") or ""
            # в тексте/имени файла назван другой объект из списка чата, а «свой» не назван — несём туда
            named = projects_named(body + " " + fname)
            for alt in CFG.get("chat_alt_projects", {}).get(str(chat), []):
                if alt in named and proj not in named:
                    proj = alt
                    break
            if msg["chat"]["type"] == "private" or is_noise(msg, CFG.get("chat_min_text_length", 120)):
                continue
            if not proj:
                if str(chat) not in STATE.setdefault("unmapped_chats", {}):
                    STATE["unmapped_chats"][str(chat)] = title
                    log(f"чат «{title}» ({chat}): не понял, какой это проект — впиши в config.source_chats")
                continue
            src_name = f"чат {title}"
            if is_duplicate(proj, msg, src_name):
                continue
            push_feed(proj, msg, title)
            if (proj in feed_only or str(chat) in CFG.get("feed_only_chats", [])) and proj not in CFG["alt_targets"]:
                continue  # Шерегеш и т.п.: только на сайт, в «Алтай обьекты» не переносим
            key = (proj, src_name, chat)
        else:
            learn_topics(msg, STATE["source_topics"])
            tid = msg.get("message_thread_id") if msg.get("is_topic_message") else None
            if not tid or is_noise(msg):
                continue
            proj, _ = resolve(tid)
            if not proj:
                continue
            src_name = STATE["source_topics"][str(tid)]
            if is_duplicate(proj, msg, src_name):
                continue
            push_feed(proj, msg, f"Горные кластеры · {src_name}")
            key = (proj, src_name, SRC)
        if batches and tuple(batches[-1][:3]) == key:
            batches[-1][3].append(msg["message_id"])
        else:
            batches.append([*key, [msg["message_id"]]])

    # сначала — то, что ждало, пока бот узнает номер топика
    still = []
    for p in STATE["pending"]:
        thread = target_thread(p["project"])
        if thread and copy(p["ids"], thread, p["project"], p["src"], p.get("chat")):
            continue
        if time.time() - p["since"] < 30 * 86400:
            still.append(p)
    for proj, src_name, chat, ids in batches:
        alt = CFG["alt_targets"].get(proj)
        if alt:
            if alt.get("chat"):
                copy(ids, alt.get("thread"), proj, src_name, chat, dest=int(alt["chat"]))
            continue
        thread = target_thread(proj)
        if thread and copy(ids, thread, proj, src_name, chat):
            continue
        log(f"ждёт: {len(ids)} сообщ. «{src_name}» — в «Алтай обьекты» пока не найден топик «{proj}»")
        still.append({"project": proj, "ids": ids, "src": src_name, "chat": chat, "since": int(time.time())})
    STATE["pending"] = still
    for (src_name, proj), n in SKIPPED.items():
        log(f"дубль пропущен: {n} сообщ. «{src_name}» → «{proj}»")
    SKIPPED.clear()
    MSG_MARKS.clear()
    prune_seen()

    if updates and not DRY:
        STATE["last_update_id"] = updates[-1]["update_id"]
    if not DRY:
        save()
    return len(updates), len(batches)


def save():
    json.dump(STATE, open(STATE_PATH, "w", encoding="utf-8"), ensure_ascii=False, indent=2)


def main():
    if LOOP_MINUTES <= 0:
        n, b = cycle(0)
        if not DRY:
            api("getUpdates", offset=STATE["last_update_id"] + 1, timeout=0)  # подтверждаем
        print(f"обновлений: {n}, пакетов: {b}, ждут: {len(STATE['pending'])}")
        return
    end = time.time() + LOOP_MINUTES * 60
    last_save = time.time()
    total_u = total_b = 0
    while time.time() < end - 60:
        try:
            clock.tick()  # часы для другого репозитория; сбой не мешает боту
        except Exception as e:
            print('часы:', type(e).__name__)
        n, b = cycle(poll=min(50, max(1, int(end - time.time() - 60))))
        total_u += n; total_b += b
        if time.time() - last_save > SAVE_EVERY and os.environ.get("SAVE_CMD"):
            os.system(os.environ["SAVE_CMD"])  # шифруем и сохраняем состояние в репозиторий
            last_save = time.time()
    api("getUpdates", offset=STATE["last_update_id"] + 1, timeout=0)
    print(f"цикл завершён: обновлений {total_u}, пакетов {total_b}, ждут {len(STATE['pending'])}")


if __name__ == "__main__":
    main()
