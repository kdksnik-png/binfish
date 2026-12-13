import asyncio
import html
import logging
import os
import random
import time

import aiosqlite
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import CallbackQuery, InlineKeyboardButton as Btn, InlineKeyboardMarkup, Message

from data import *

TOKEN = os.getenv("BOT_TOKEN", "")
DB_PATH = os.getenv("DB_PATH", "binfish.db")
router = Router()
DB: aiosqlite.Connection = None  # type: ignore

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY, name TEXT, bin INTEGER DEFAULT 0, xp INTEGER DEFAULT 0,
  caught INTEGER DEFAULT 0, loc TEXT DEFAULT 'pond', rod TEXT DEFAULT 'bamboo',
  acc TEXT DEFAULT '', bait TEXT DEFAULT '', last_fish REAL DEFAULT 0,
  voyage_end REAL DEFAULT 0, voyage_loc TEXT DEFAULT '', voyage_ship TEXT DEFAULT '',
  clan_id INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS inv(
  uid INTEGER, kind TEXT, key TEXT, qty INTEGER DEFAULT 1, lvl INTEGER DEFAULT 0,
  PRIMARY KEY(uid, kind, key));
CREATE TABLE IF NOT EXISTS clans(
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE COLLATE NOCASE,
  owner INTEGER, bank INTEGER DEFAULT 0, lvl INTEGER DEFAULT 1);
"""


# ───────────── работа с БД ─────────────
async def q1(sql, *a):
    cur = await DB.execute(sql, a)
    return await cur.fetchone()


async def qa(sql, *a):
    cur = await DB.execute(sql, a)
    return await cur.fetchall()


async def ex(sql, *a):
    await DB.execute(sql, a)
    await DB.commit()


async def get_user(uid, name="Рыбак"):
    u = await q1("SELECT * FROM users WHERE id=?", uid)
    if not u:
        await ex("INSERT INTO users(id,name) VALUES(?,?)", uid, name)
        await inv_add(uid, "rod", "bamboo")
        await inv_add(uid, "loc", "pond")
        u = await q1("SELECT * FROM users WHERE id=?", uid)
    return u


async def inv_get(uid, kind, key):
    return await q1("SELECT qty,lvl FROM inv WHERE uid=? AND kind=? AND key=?", uid, kind, key)


async def inv_add(uid, kind, key, qty=1):
    await ex("INSERT INTO inv(uid,kind,key,qty,lvl) VALUES(?,?,?,?,0) "
             "ON CONFLICT(uid,kind,key) DO UPDATE SET qty=qty+?", uid, kind, key, qty, qty)


# ───────────── игровая логика ─────────────
def n(x):
    return f"{int(x):,}".replace(",", " ")


def level_of(xp):
    return int((xp / 40) ** 0.5) + 1


def fmt_time(sec):
    sec = max(0, int(sec))
    h, m, s = sec // 3600, sec % 3600 // 60, sec % 60
    return (f"{h}ч " if h else "") + (f"{m}м " if m or h else "") + f"{s}с"


async def clan_info(clan_id):
    if not clan_id:
        return None
    c = await q1("SELECT * FROM clans WHERE id=?", clan_id)
    if not c:
        return None
    cnt = (await q1("SELECT COUNT(*) c FROM users WHERE clan_id=?", clan_id))["c"]
    bonus = min(cnt, 25) * 0.01 + (c["lvl"] - 1) * 0.05
    return dict(row=c, members=cnt, bonus=bonus)


async def stats(u):
    uid = u["id"]
    rod = RODS[u["rod"]]
    r = await inv_get(uid, "rod", u["rod"])
    rlv = r["lvl"] if r else 0
    luck = rod["luck"] * (1 + UPG_BONUS * rlv)
    bonus = 0.0
    if u["acc"] and u["acc"] in ACCS:
        a = ACCS[u["acc"]]
        r = await inv_get(uid, "acc", u["acc"])
        lv = r["lvl"] if r else 0
        luck += a["luck"] * (1 + UPG_BONUS * lv)
        bonus += a["bonus"] * (1 + UPG_BONUS * lv)
    bait = None
    if u["bait"] and u["bait"] in BAITS:
        r = await inv_get(uid, "bait", u["bait"])
        if r and r["qty"] > 0:
            bait = BAITS[u["bait"]]
            luck += bait["luck"]
            bonus += bait["bonus"]
    ci = await clan_info(u["clan_id"])
    cb = ci["bonus"] if ci else 0.0
    bonus += cb
    cd = rod["cd"] * (1 - 0.02 * rlv)
    return dict(luck=luck, bonus=bonus, cd=cd, bait=bait, rlv=rlv, clan_bonus=cb)


def roll(loc, luck, bonus):
    fish = LOCATIONS[loc]["fish"]
    weights = [w * (1 + luck * i) for i, (_, _, w, _) in enumerate(fish)]
    name, emoji, _, value = random.choices(fish, weights)[0]
    val = max(1, int(value * random.uniform(0.8, 1.25) * (1 + bonus)))
    return name, emoji, val


def price_of(kind, key):
    p = SHOP[kind][key]["price"]
    return p * BAIT_PACK if kind == "bait" else p


def upg_cost(kind, key, lvl):
    base = max(SHOP[kind][key]["price"], 300)
    return int(base * 0.6 * (lvl + 1) ** 1.5)


# ───────────── интерфейс ─────────────
def main_kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [Btn(text="🎣 Рыбачить", callback_data="fish"), Btn(text="🚢 Заплыв", callback_data="voy")],
        [Btn(text="🎒 Снаряжение", callback_data="inv"), Btn(text="🛒 Магазин", callback_data="shop")],
        [Btn(text="🗺 Локации", callback_data="locs"), Btn(text="👤 Профиль", callback_data="profile")],
        [Btn(text="🛡 Клан", callback_data="clan"), Btn(text="🏆 Топ", callback_data="top")],
    ])


def back_kb(extra=None):
    rows = [extra] if extra else []
    rows.append([Btn(text="🏠 Меню", callback_data="menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def show(ev, text, kb=None):
    if isinstance(ev, CallbackQuery):
        try:
            await ev.message.edit_text(text, reply_markup=kb)
        except TelegramBadRequest:
            pass
        await ev.answer()
    else:
        await ev.answer(text, reply_markup=kb)


def uname(ev):
    return html.escape(ev.from_user.full_name or "Рыбак")


@router.message(CommandStart())
@router.message(Command("menu"))
async def cmd_start(m: Message):
    await get_user(m.from_user.id, m.from_user.full_name)
    await m.answer(
        f"🎣 <b>Добро пожаловать в BinFish, {uname(m)}!</b>\n\n"
        f"Лови рыбу, зарабатывай <b>{CURRENCY}</b>, покупай удочки, наживку и аксессуары, "
        f"улучшай их, открывай новые локации, отправляйся в заплывы на кораблях "
        f"и вступай в кланы!", reply_markup=main_kb())


@router.callback_query(F.data == "menu")
async def cb_menu(cb: CallbackQuery):
    await get_user(cb.from_user.id, cb.from_user.full_name)
    await show(cb, "🎣 <b>Главное меню</b>", main_kb())


# ───────────── рыбалка ─────────────
@router.callback_query(F.data == "fish")
async def cb_fish(cb: CallbackQuery):
    u = await get_user(cb.from_user.id, cb.from_user.full_name)
    if u["voyage_end"] > 0:
        return await cb.answer("🚢 Ты в заплыве! Забери добычу в меню «Заплыв».", show_alert=True)
    st = await stats(u)
    now = time.time()
    wait = u["last_fish"] + st["cd"] - now
    if wait > 0:
        return await cb.answer(f"⏳ Подожди ещё {wait:.0f} с", show_alert=False)

    used_bait = ""
    if st["bait"]:
        await ex("UPDATE inv SET qty=qty-1 WHERE uid=? AND kind='bait' AND key=?", u["id"], u["bait"])
        used_bait = f"\n{st['bait']['name']} использована"
    name, emoji, val = roll(u["loc"], st["luck"], st["bonus"])
    xp = val // 5 + 1
    await ex("UPDATE users SET bin=bin+?, xp=xp+?, caught=caught+1, last_fish=? WHERE id=?",
             val, xp, now, u["id"])
    u2 = await get_user(u["id"])
    text = (f"{LOCATIONS[u['loc']]['name']}\n\n{emoji} Поймано: <b>{name}</b>\n"
            f"💰 +{n(val)} {CURRENCY}  (✨ +{xp} XP){used_bait}\n\n"
            f"Баланс: <b>{n(u2['bin'])} {CURRENCY}</b>")
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [Btn(text="🎣 Ещё раз", callback_data="fish")],
        [Btn(text="🏠 Меню", callback_data="menu")]])
    await show(cb, text, kb)


# ───────────── профиль ─────────────
@router.message(Command("profile"))
@router.callback_query(F.data == "profile")
async def cb_profile(ev):
    u = await get_user(ev.from_user.id, ev.from_user.full_name)
    st = await stats(u)
    ci = await clan_info(u["clan_id"])
    acc = ACCS[u["acc"]]["name"] if u["acc"] in ACCS else "—"
    bait = "—"
    if st["bait"]:
        r = await inv_get(u["id"], "bait", u["bait"])
        bait = f"{st['bait']['name']} ×{r['qty']}"
    text = (f"👤 <b>{html.escape(u['name'])}</b>\n"
            f"⭐ Уровень: {level_of(u['xp'])} ({n(u['xp'])} XP)\n"
            f"💰 Баланс: <b>{n(u['bin'])} {CURRENCY}</b>\n"
            f"🐟 Поймано: {n(u['caught'])}\n\n"
            f"📍 Локация: {LOCATIONS[u['loc']]['name']}\n"
            f"🎣 Удочка: {RODS[u['rod']]['name']} (ур. {st['rlv']})\n"
            f"🪱 Наживка: {bait}\n"
            f"🎩 Аксессуар: {acc}\n\n"
            f"🍀 Удача: {st['luck']:.2f} | 📈 Бонус к улову: +{st['bonus'] * 100:.0f}%\n"
            f"⏱ Кулдаун: {st['cd']:.1f} с\n"
            f"🛡 Клан: {html.escape(ci['row']['name']) if ci else 'нет'}")
    await show(ev, text, back_kb())


# ───────────── магазин ─────────────
@router.callback_query(F.data == "shop")
async def cb_shop(cb: CallbackQuery):
    rows = [[Btn(text=t, callback_data=f"shop:{k}")] for k, t in SHOP_TITLES.items()]
    rows.append([Btn(text="🏠 Меню", callback_data="menu")])
    u = await get_user(cb.from_user.id)
    await show(cb, f"🛒 <b>Магазин</b>\nБаланс: {n(u['bin'])} {CURRENCY}",
               InlineKeyboardMarkup(inline_keyboard=rows))


@router.callback_query(F.data.startswith("shop:"))
async def cb_shop_cat(cb: CallbackQuery):
    kind = cb.data.split(":")[1]
    u = await get_user(cb.from_user.id)
    lines, rows = [f"<b>{SHOP_TITLES[kind]}</b>  (баланс: {n(u['bin'])} {CURRENCY})\n"], []
    for key, it in SHOP[kind].items():
        owned = await inv_get(u["id"], kind, key)
        p = price_of(kind, key)
        if kind == "bait":
            desc = f"🍀 +{it['luck']} | 📈 +{it['bonus'] * 100:.0f}%  (пачка {BAIT_PACK} шт.)"
            have = f" — у тебя: {owned['qty']}" if owned else ""
        elif kind == "rod":
            desc = f"🍀 {it['luck']} | ⏱ {it['cd']} с"
            have = " — ✅ есть" if owned else ""
        elif kind == "acc":
            desc = f"🍀 +{it['luck']} | 📈 +{it['bonus'] * 100:.0f}%"
            have = " — ✅ есть" if owned else ""
        elif kind == "ship":
            desc = f"⏳ {fmt_time(it['dur'])} | 🎣 {it['casts']} заброс. | ×{it['mult']}"
            have = " — ✅ есть" if owned else ""
        else:
            desc = f"{len(it['fish'])} видов рыбы"
            have = " — ✅ открыта" if owned else ""
        lines.append(f"{it['name']} — {n(p)} {CURRENCY}\n   {desc}{have}")
        if kind == "bait" or not owned:
            rows.append([Btn(text=f"Купить {it['name']} · {n(p)}", callback_data=f"buy:{kind}:{key}")])
    rows.append([Btn(text="⬅️ Назад", callback_data="shop"), Btn(text="🏠 Меню", callback_data="menu")])
    await show(cb, "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows))


@router.callback_query(F.data.startswith("buy:"))
async def cb_buy(cb: CallbackQuery):
    _, kind, key = cb.data.split(":")
    if kind not in SHOP or key not in SHOP[kind]:
        return await cb.answer("Нет такого товара")
    u = await get_user(cb.from_user.id)
    if kind != "bait" and await inv_get(u["id"], kind, key):
        return await cb.answer("Уже куплено", show_alert=True)
    p = price_of(kind, key)
    if u["bin"] < p:
        return await cb.answer(f"Не хватает {n(p - u['bin'])} {CURRENCY}", show_alert=True)
    await ex("UPDATE users SET bin=bin-? WHERE id=?", p, u["id"])
    await inv_add(u["id"], kind, key, BAIT_PACK if kind == "bait" else 1)
    if kind in ("rod", "acc", "bait"):
        await ex(f"UPDATE users SET {kind}=? WHERE id=?", key, u["id"])
    await cb.answer(f"✅ Куплено: {SHOP[kind][key]['name']}", show_alert=True)
    cb.data = f"shop:{kind}"
    await cb_shop_cat(cb)


# ───────────── снаряжение ─────────────
@router.callback_query(F.data == "inv")
async def cb_inv(cb: CallbackQuery):
    u = await get_user(cb.from_user.id)
    lines, rows = ["🎒 <b>Снаряжение</b>  (✅ — надето)\n"], []
    for kind in ("rod", "acc", "bait"):
        items = await qa("SELECT key,qty,lvl FROM inv WHERE uid=? AND kind=?", u["id"], kind)
        for it in items:
            if kind == "bait" and it["qty"] <= 0:
                continue
            d = SHOP[kind][it["key"]]
            on = "✅ " if u[kind] == it["key"] else ""
            extra = f"×{it['qty']}" if kind == "bait" else f"ур. {it['lvl']}/{MAX_UPG}"
            lines.append(f"{on}{d['name']} {extra}")
            row = [Btn(text=f"{on}{d['name']}", callback_data=f"eq:{kind}:{it['key']}")]
            if kind != "bait" and it["lvl"] < MAX_UPG:
                row.append(Btn(text=f"⬆️ {n(upg_cost(kind, it['key'], it['lvl']))}",
                               callback_data=f"up:{kind}:{it['key']}"))
            rows.append(row)
    if u["acc"] == "":
        lines.append("\n🎩 Аксессуаров нет — загляни в магазин")
    rows.append([Btn(text="🛒 Магазин", callback_data="shop"), Btn(text="🏠 Меню", callback_data="menu")])
    lines.append(f"\n⬆️ — улучшение (+{UPG_BONUS * 100:.0f}% к характеристикам за уровень)")
    await show(cb, "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows))


@router.callback_query(F.data.startswith("eq:"))
async def cb_equip(cb: CallbackQuery):
    _, kind, key = cb.data.split(":")
    if kind not in ("rod", "acc", "bait", "loc") or key not in SHOP[kind]:
        return await cb.answer()
    r = await inv_get(cb.from_user.id, kind, key)
    if not r or (kind == "bait" and r["qty"] <= 0):
        return await cb.answer("У тебя этого нет", show_alert=True)
    await ex(f"UPDATE users SET {kind}=? WHERE id=?", key, cb.from_user.id)
    if kind == "loc":
        return await cb_locs(cb)
    await cb_inv(cb)


@router.callback_query(F.data.startswith("up:"))
async def cb_upgrade(cb: CallbackQuery):
    _, kind, key = cb.data.split(":")
    if kind not in ("rod", "acc"):
        return await cb.answer()
    u = await get_user(cb.from_user.id)
    r = await inv_get(u["id"], kind, key)
    if not r:
        return await cb.answer("У тебя этого нет", show_alert=True)
    if r["lvl"] >= MAX_UPG:
        return await cb.answer("Максимальный уровень", show_alert=True)
    cost = upg_cost(kind, key, r["lvl"])
    if u["bin"] < cost:
        return await cb.answer(f"Нужно {n(cost)} {CURRENCY}", show_alert=True)
    await ex("UPDATE users SET bin=bin-? WHERE id=?", cost, u["id"])
    await ex("UPDATE inv SET lvl=lvl+1 WHERE uid=? AND kind=? AND key=?", u["id"], kind, key)
    await cb.answer(f"⬆️ Улучшено до ур. {r['lvl'] + 1}!", show_alert=True)
    await cb_inv(cb)


# ───────────── локации ─────────────
@router.callback_query(F.data == "locs")
async def cb_locs(cb: CallbackQuery):
    u = await get_user(cb.from_user.id)
    lines, rows = [f"🗺 <b>Локации</b>  (баланс: {n(u['bin'])} {CURRENCY})\n"], []
    for key, loc in LOCATIONS.items():
        owned = await inv_get(u["id"], "loc", key)
        best = loc["fish"][-1]
        mark = "📍 " if u["loc"] == key else ""
        lines.append(f"{mark}{loc['name']} — {'открыта' if owned else n(loc['price']) + ' ' + CURRENCY}\n"
                     f"   Редкая добыча: {best[1]} {best[0]} (~{n(best[3])})")
        if owned:
            if u["loc"] != key:
                rows.append([Btn(text=f"🚤 Плыть: {loc['name']}", callback_data=f"eq:loc:{key}")])
        else:
            rows.append([Btn(text=f"🔓 Открыть {loc['name']} · {n(loc['price'])}",
                             callback_data=f"buy:loc:{key}")])
    rows.append([Btn(text="🏠 Меню", callback_data="menu")])
    await show(cb, "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows))


# ───────────── заплывы ─────────────
@router.callback_query(F.data == "voy")
async def cb_voyage(cb: CallbackQuery):
    u = await get_user(cb.from_user.id)
    now = time.time()
    if u["voyage_end"] > 0:
        ship = SHIPS[u["voyage_ship"]]
        left = u["voyage_end"] - now
        loc = LOCATIONS[u["voyage_loc"]]["name"]
        if left > 0:
            kb = back_kb([Btn(text="🔄 Обновить", callback_data="voy")])
            return await show(cb, f"{ship['name']} в плавании: {loc}\n⏳ Осталось: {fmt_time(left)}", kb)
        kb = back_kb([Btn(text="💰 Забрать добычу", callback_data="voy_claim")])
        return await show(cb, f"{ship['name']} вернулась из {loc}! Забирай добычу 🎉", kb)

    ships = await qa("SELECT key FROM inv WHERE uid=? AND kind='ship'", u["id"])
    if not ships:
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [Btn(text="🛒 Купить корабль", callback_data="shop:ship")],
            [Btn(text="🏠 Меню", callback_data="menu")]])
        return await show(cb, "🚢 У тебя нет кораблей. Купи первый в магазине!", kb)
    rows = []
    lines = [f"🚢 <b>Заплыв</b>\nЛокация: {LOCATIONS[u['loc']]['name']}\n"
             f"Выбери корабль — он будет ловить рыбу сам, пока ты занимаешься другими делами.\n"]
    for s in ships:
        sh = SHIPS[s["key"]]
        lines.append(f"{sh['name']}: {fmt_time(sh['dur'])}, {sh['casts']} забросов, ×{sh['mult']}")
        rows.append([Btn(text=f"▶️ {sh['name']}", callback_data=f"voy_go:{s['key']}")])
    rows.append([Btn(text="🏠 Меню", callback_data="menu")])
    await show(cb, "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows))


@router.callback_query(F.data.startswith("voy_go:"))
async def cb_voyage_go(cb: CallbackQuery):
    key = cb.data.split(":")[1]
    u = await get_user(cb.from_user.id)
    if u["voyage_end"] > 0:
        return await cb.answer("Ты уже в заплыве", show_alert=True)
    if key not in SHIPS or not await inv_get(u["id"], "ship", key):
        return await cb.answer("Нет такого корабля", show_alert=True)
    await ex("UPDATE users SET voyage_end=?, voyage_loc=?, voyage_ship=? WHERE id=?",
             time.time() + SHIPS[key]["dur"], u["loc"], key, u["id"])
    await cb_voyage(cb)


@router.callback_query(F.data == "voy_claim")
async def cb_voyage_claim(cb: CallbackQuery):
    u = await get_user(cb.from_user.id)
    if u["voyage_end"] <= 0 or u["voyage_end"] > time.time():
        return await cb.answer("Заплыв ещё не окончен", show_alert=True)
    ship, loc = SHIPS[u["voyage_ship"]], u["voyage_loc"]
    st = await stats(u)
    luck, bonus = st["luck"] - (st["bait"]["luck"] if st["bait"] else 0), \
        st["bonus"] - (st["bait"]["bonus"] if st["bait"] else 0)
    total, best = 0, ("", "", 0)
    for _ in range(ship["casts"]):
        name, emoji, val = roll(loc, luck, bonus)
        val = int(val * ship["mult"])
        total += val
        if val > best[2]:
            best = (name, emoji, val)
    xp = total // 5 + ship["casts"]
    await ex("UPDATE users SET bin=bin+?, xp=xp+?, caught=caught+?, voyage_end=0, voyage_loc='', "
             "voyage_ship='' WHERE id=?", total, xp, ship["casts"], u["id"])
    text = (f"{ship['name']} вернулась!\n\n🐟 Поймано: {ship['casts']} шт.\n"
            f"🏆 Лучший улов: {best[1]} {best[0]} (+{n(best[2])})\n"
            f"💰 Добыча: <b>+{n(total)} {CURRENCY}</b>  (✨ +{n(xp)} XP)")
    await show(cb, text, back_kb([Btn(text="🚢 Новый заплыв", callback_data="voy")]))


# ───────────── топ ─────────────
@router.message(Command("top"))
@router.callback_query(F.data == "top")
async def cb_top(ev):
    users = await qa("SELECT name,bin FROM users ORDER BY bin DESC LIMIT 10")
    clans = await qa("SELECT name,bank,lvl FROM clans ORDER BY lvl DESC, bank DESC LIMIT 5")
    medals = ["🥇", "🥈", "🥉"] + ["▫️"] * 7
    text = "🏆 <b>Топ рыбаков</b>\n" + "\n".join(
        f"{medals[i]} {html.escape(u['name'])} — {n(u['bin'])}" for i, u in enumerate(users))
    if clans:
        text += "\n\n🛡 <b>Топ кланов</b>\n" + "\n".join(
            f"▫️ {html.escape(c['name'])} (ур. {c['lvl']}, банк {n(c['bank'])})" for c in clans)
    await show(ev, text, back_kb())


# ───────────── кланы ─────────────
CLAN_HELP = ("\n\n<b>Команды клана:</b>\n"
             "/clan_create &lt;название&gt; — создать (" + f"{n(CLAN_CREATE_COST)} {CURRENCY})\n"
             "/clan_join &lt;название&gt; — вступить\n"
             "/clan_leave — выйти\n"
             "/donate &lt;сумма&gt; — пожертвовать в банк клана\n"
             "/clan_up — улучшить клан (глава)\n"
             "/clan_top — список кланов")


@router.message(Command("clan"))
@router.callback_query(F.data == "clan")
async def cb_clan(ev):
    u = await get_user(ev.from_user.id, ev.from_user.full_name)
    ci = await clan_info(u["clan_id"])
    if not ci:
        return await show(ev, "🛡 Ты не состоял в клане. Клан даёт бонус к улову!" + CLAN_HELP, back_kb())
    c = ci["row"]
    members = await qa("SELECT name FROM users WHERE clan_id=? ORDER BY xp DESC LIMIT 15", c["id"])
    owner = await q1("SELECT name FROM users WHERE id=?", c["owner"])
    text = (f"🛡 <b>{html.escape(c['name'])}</b>  (ур. {c['lvl']}/10)\n"
            f"👑 Глава: {html.escape(owner['name']) if owner else '?'}\n"
            f"👥 Участников: {ci['members']}/{CLAN_MAX_MEMBERS}\n"
            f"🏦 Банк: {n(c['bank'])} {CURRENCY}\n"
            f"📈 Бонус к улову: +{ci['bonus'] * 100:.0f}%\n"
            f"⬆️ Следующий уровень: {n(20000 * c['lvl'])} {CURRENCY} в банке\n\n"
            + "\n".join(f"• {html.escape(m['name'])}" for m in members) + CLAN_HELP)
    await show(ev, text, back_kb())


@router.message(Command("clan_create"))
async def cmd_clan_create(m: Message, command: CommandObject):
    u = await get_user(m.from_user.id, m.from_user.full_name)
    name = (command.args or "").strip()
    if u["clan_id"]:
        return await m.answer("Ты уже в клане. Сначала /clan_leave")
    if not 3 <= len(name) <= 20:
        return await m.answer("Название клана: от 3 до 20 символов.")
    if u["bin"] < CLAN_CREATE_COST:
        return await m.answer(f"Нужно {n(CLAN_CREATE_COST)} {CURRENCY}.")
    if await q1("SELECT 1 FROM clans WHERE name=?", name):
        return await m.answer("Клан с таким названием уже есть.")
    cur = await DB.execute("INSERT INTO clans(name,owner) VALUES(?,?)", (name, u["id"]))
    await DB.commit()
    await ex("UPDATE users SET bin=bin-?, clan_id=? WHERE id=?", CLAN_CREATE_COST, cur.lastrowid, u["id"])
    await m.answer(f"🛡 Клан <b>{html.escape(name)}</b> создан!")


@router.message(Command("clan_join"))
async def cmd_clan_join(m: Message, command: CommandObject):
    u = await get_user(m.from_user.id, m.from_user.full_name)
    if u["clan_id"]:
        return await m.answer("Ты уже в клане.")
    c = await q1("SELECT * FROM clans WHERE name=?", (command.args or "").strip())
    if not c:
        return await m.answer("Клан не найден. Список: /clan_top")
    ci = await clan_info(c["id"])
    if ci["members"] >= CLAN_MAX_MEMBERS:
        return await m.answer("В клане нет мест.")
    await ex("UPDATE users SET clan_id=? WHERE id=?", c["id"], u["id"])
    await m.answer(f"✅ Ты вступил в клан <b>{html.escape(c['name'])}</b>!")


@router.message(Command("clan_leave"))
async def cmd_clan_leave(m: Message):
    u = await get_user(m.from_user.id, m.from_user.full_name)
    ci = await clan_info(u["clan_id"])
    if not ci:
        return await m.answer("Ты не в клане.")
    c = ci["row"]
    if c["owner"] == u["id"]:
        other = await q1("SELECT id FROM users WHERE clan_id=? AND id!=? ORDER BY xp DESC", c["id"], u["id"])
        if other:
            await ex("UPDATE clans SET owner=? WHERE id=?", other["id"], c["id"])
        else:
            await ex("DELETE FROM clans WHERE id=?", c["id"])
    await ex("UPDATE users SET clan_id=0 WHERE id=?", u["id"])
    await m.answer("Ты покинул клан.")


@router.message(Command("donate"))
async def cmd_donate(m: Message, command: CommandObject):
    u = await get_user(m.from_user.id, m.from_user.full_name)
    if not u["clan_id"]:
        return await m.answer("Ты не в клане.")
    try:
        amount = int(command.args)
    except (TypeError, ValueError):
        return await m.answer("Использование: /donate 1000")
    if amount <= 0 or amount > u["bin"]:
        return await m.answer("Некорректная сумма или не хватает средств.")
    await ex("UPDATE users SET bin=bin-? WHERE id=?", amount, u["id"])
    await ex("UPDATE clans SET bank=bank+? WHERE id=?", amount, u["clan_id"])
    await m.answer(f"🏦 В банк клана внесено {n(amount)} {CURRENCY}.")


@router.message(Command("clan_up"))
async def cmd_clan_up(m: Message):
    u = await get_user(m.from_user.id, m.from_user.full_name)
    ci = await clan_info(u["clan_id"])
    if not ci or ci["row"]["owner"] != u["id"]:
        return await m.answer("Улучшать клан может только глава.")
    c = ci["row"]
    cost = 20000 * c["lvl"]
    if c["lvl"] >= 10:
        return await m.answer("Максимальный уровень клана.")
    if c["bank"] < cost:
        return await m.answer(f"В банке нужно {n(cost)} {CURRENCY} (сейчас {n(c['bank'])}).")
    await ex("UPDATE clans SET bank=bank-?, lvl=lvl+1 WHERE id=?", cost, c["id"])
    await m.answer(f"⬆️ Клан улучшен до уровня {c['lvl'] + 1}! Бонус к улову вырос на 5%.")


@router.message(Command("clan_top"))
async def cmd_clan_top(m: Message):
    clans = await qa("SELECT name,lvl,bank FROM clans ORDER BY lvl DESC, bank DESC LIMIT 15")
    if not clans:
        return await m.answer("Кланов пока нет. Создай первый: /clan_create")
    await m.answer("🛡 <b>Кланы</b>\n" + "\n".join(
        f"• {html.escape(c['name'])} — ур. {c['lvl']}, банк {n(c['bank'])}" for c in clans))


# ───────────── запуск ─────────────
async def main():
    global DB
    logging.basicConfig(level=logging.INFO)
    if not TOKEN:
        raise SystemExit("Укажи токен: export BOT_TOKEN=123456:ABC...")
    DB = await aiosqlite.connect(DB_PATH)
    DB.row_factory = aiosqlite.Row
    await DB.executescript(SCHEMA)
    await DB.commit()
    bot = Bot(TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher()
    dp.include_router(router)
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
