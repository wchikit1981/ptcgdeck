# limitless_full_analyzer.py
# 完整整合版：Labs 大型賽事 + 日本 City League + 試 Deck 模擬器
# 使用方式：python -m streamlit run limitless_full_analyzer.py

import io
import json
import math
import os
import random
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from urllib.parse import quote_plus, urljoin

import pandas as pd
import plotly.express as px
import requests
import streamlit as st
from bs4 import BeautifulSoup
from PIL import Image, ImageDraw, ImageFont

# ========================= 常數 =========================
MAIN_BASE = "https://limitlesstcg.com"
LABS_BASE = "https://labs.limitlesstcg.com"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}

# 本機存檔目錄（與程式同層的 limitless_data/）
DATA_DIR = Path(__file__).resolve().parent / "limitless_data"
DATA_CITY = DATA_DIR / "city"
DATA_LABS = DATA_DIR / "labs"
DATA_DECKS = DATA_DIR / "decklists"


def ensure_data_dirs() -> None:
    for d in (DATA_DIR, DATA_CITY, DATA_LABS, DATA_DECKS):
        d.mkdir(parents=True, exist_ok=True)


def _ts() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def save_dataframe(df: pd.DataFrame, folder: Path, prefix: str) -> Path | None:
    """把 DataFrame 存成 CSV，回傳檔案路徑。"""
    if df is None or df.empty:
        return None
    ensure_data_dirs()
    path = folder / f"{prefix}_{_ts()}.csv"
    df.to_csv(path, index=False, encoding="utf-8-sig")
    # 同時寫一份 latest，方便下次一鍵載入
    latest = folder / f"{prefix}_latest.csv"
    df.to_csv(latest, index=False, encoding="utf-8-sig")
    return path


def load_dataframe(path: Path | str) -> pd.DataFrame:
    path = Path(path)
    if not path.exists():
        return pd.DataFrame()
    try:
        return pd.read_csv(path, encoding="utf-8-sig")
    except Exception:
        try:
            return pd.read_csv(path)
        except Exception:
            return pd.DataFrame()


def list_saved_files(folder: Path, pattern: str = "*.csv") -> list[Path]:
    ensure_data_dirs()
    if not folder.exists():
        return []
    files = sorted(folder.glob(pattern), key=lambda p: p.stat().st_mtime, reverse=True)
    return files


def save_decklist_snapshot(title: str, df_cards: pd.DataFrame, source: str, player: str = "") -> Path | None:
    """把單份卡表存成 JSON + CSV，方便日後重開。"""
    if df_cards is None or df_cards.empty:
        return None
    ensure_data_dirs()
    safe = re.sub(r"[^\w\-]+", "_", f"{source}_{player}_{title}")[:60] or "deck"
    stamp = _ts()
    base = DATA_DECKS / f"{safe}_{stamp}"
    df_cards.to_csv(f"{base}.csv", index=False, encoding="utf-8-sig")
    meta = {
        "title": title,
        "player": player,
        "source": source,
        "saved_at": datetime.now().isoformat(timespec="seconds"),
        "total_cards": int(df_cards["count"].sum()) if "count" in df_cards.columns else 0,
    }
    with open(f"{base}.json", "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
    return Path(f"{base}.csv")


st.set_page_config(
    page_title="Limitless Full Analyzer",
    page_icon="🃏",
    layout="wide",
    initial_sidebar_state="expanded",
)

# ========================= 通用工具 =========================
def _fix_mojibake(text: str) -> str:
    if not text:
        return text
    try:
        return text.encode("latin-1").decode("utf-8")
    except Exception:
        return text


@st.cache_data(ttl=1800, show_spinner=False)
def fetch_html(url: str) -> tuple[str | None, str | None]:
    try:
        resp = requests.get(url, headers=HEADERS, timeout=20)
        resp.raise_for_status()
        if not resp.encoding or resp.encoding.lower() in {"iso-8859-1", "latin-1"}:
            resp.encoding = "utf-8"
        try:
            html = resp.content.decode("utf-8")
        except UnicodeDecodeError:
            html = resp.text
        return _fix_mojibake(html), None
    except requests.RequestException as exc:
        return None, f"無法抓取：{exc}"


@st.cache_data(ttl=86400, show_spinner=False)
def fetch_card_image(image_url: str) -> Image.Image | None:
    if not image_url:
        return None
    candidates = [image_url]
    # 若是 MD 失敗，自動退回 XS / 原圖
    if "_MD." in image_url:
        candidates.append(image_url.replace("_MD.", "_XS."))
        candidates.append(re.sub(r"_MD\.(png|jpg|webp)$", r".\1", image_url, flags=re.I))
    elif "_XS." in image_url:
        candidates.append(image_url.replace("_XS.", "_MD."))
    for url in candidates:
        try:
            resp = requests.get(url, headers=HEADERS, timeout=12)
            if resp.status_code != 200:
                continue
            return Image.open(io.BytesIO(resp.content)).convert("RGBA")
        except Exception:
            continue
    return None


def build_placeholder_card(card_name: str, width: int = 240, height: int = 335) -> Image.Image:
    card = Image.new("RGBA", (width, height), (36, 40, 48, 255))
    draw = ImageDraw.Draw(card)
    draw.rounded_rectangle([4, 4, width - 4, height - 4], radius=14, outline=(110, 120, 138, 255), width=2)
    font = ImageFont.load_default()
    lines, cur = [], ""
    for w in card_name.split():
        test = f"{cur} {w}".strip()
        if len(test) <= 18:
            cur = test
        else:
            if cur:
                lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    y = height // 2 - len(lines) * 10 - 15
    for line in lines[:5]:
        bbox = draw.textbbox((0, 0), line, font=font)
        tw = bbox[2] - bbox[0]
        draw.text(((width - tw) // 2, y), line, fill=(235, 240, 248, 255), font=font)
        y += 18
    return card


def render_deck_grid(
    df_cards: pd.DataFrame,
    cols: int = 8,
    card_w: int = 240,
    card_h: int = 335,
    gap: int = 12,
    pad: int = 18,
) -> Image.Image:
    items = []
    for _, row in df_cards.iterrows():
        qty = int(row.get("count", 1))
        name = str(row.get("card_name", "Unknown")).strip()
        img_url = str(row.get("image_url", "")).strip()
        if qty > 0 and name:
            items.append({"count": qty, "name": name, "image_url": img_url})
    if not items:
        return Image.new("RGBA", (600, 200), (24, 25, 28, 255))

    rows_count = (len(items) + cols - 1) // cols
    canvas_w = pad * 2 + cols * card_w + (cols - 1) * gap
    canvas_h = pad * 2 + rows_count * card_h + (rows_count - 1) * gap
    canvas = Image.new("RGBA", (canvas_w, canvas_h), (24, 25, 28, 255))
    draw = ImageDraw.Draw(canvas)

    badge_font = None
    for path in [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "C:/Windows/Fonts/arialbd.ttf",
        "C:/Windows/Fonts/segoeuib.ttf",
    ]:
        try:
            badge_font = ImageFont.truetype(path, 64)
            break
        except Exception:
            continue
    if badge_font is None:
        badge_font = ImageFont.load_default()

    for idx, item in enumerate(items):
        r, c = divmod(idx, cols)
        x = pad + c * (card_w + gap)
        y = pad + r * (card_h + gap)
        card_img = fetch_card_image(item["image_url"]) if item["image_url"] else None
        if card_img is None:
            card_img = build_placeholder_card(item["name"], card_w, card_h)
        else:
            card_img = card_img.resize((card_w, card_h), Image.Resampling.LANCZOS)
        canvas.paste(card_img, (x, y), card_img)

        badge_text = str(item["count"])
        bbox = draw.textbbox((0, 0), badge_text, font=badge_font)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        bw, bh = max(56, tw + 26), max(38, th + 12)
        bx = x + (card_w - bw) // 2
        by = y + card_h - bh - 10
        draw.rounded_rectangle(
            [bx, by, bx + bw, by + bh],
            radius=8,
            fill=(214, 34, 54, 245),
            outline=(255, 255, 255, 220),
            width=2,
        )
        draw.text(
            (bx + (bw - tw) // 2, by + (bh - th) // 2 - 2),
            badge_text,
            fill=(255, 255, 255, 255),
            font=badge_font,
        )
    return canvas


def to_excel_bytes(sheets: dict[str, pd.DataFrame]) -> bytes:
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as writer:
        for name, df in sheets.items():
            safe = (name or "Sheet")[:31]
            (df if not df.empty else pd.DataFrame({"info": ["無資料"]})).to_excel(
                writer, sheet_name=safe, index=False
            )
    buf.seek(0)
    return buf.getvalue()


def _extract_deck(container) -> str:
    if container is None:
        return ""
    names = []
    for img in container.find_all("img"):
        src = (img.get("src") or img.get("data-src") or "").lower()
        alt = re.sub(r"\s+", " ", (img.get("alt") or "")).strip()
        if "pokemon/" in src and alt and not re.fullmatch(r"[A-Z]{2,3}", alt):
            names.append(alt)
    if names:
        return " ".join(dict.fromkeys(names))
    a = container.find("a", href=re.compile(r"/decks/"))
    if a:
        txt = re.sub(r"\s+", " ", a.get_text(" ", strip=True)).strip()
        if txt:
            return txt
    txt = re.sub(r"\s+", " ", container.get_text(" ", strip=True)).strip()
    if txt and not re.fullmatch(r"[\d\-\s\.%]+", txt):
        return txt
    return ""


# ========================= Labs 解析 =========================
@st.cache_data(ttl=3600, show_spinner=False)
def fetch_labs_events() -> list[dict]:
    html, err = fetch_html(LABS_BASE)
    if err or not html:
        return []
    soup = BeautifulSoup(html, "html.parser")
    events = []
    for a in soup.find_all("a", href=re.compile(r"^/\d{4}/standings")):
        code = a["href"].strip("/").split("/")[0]
        parent = a.find_parent(["li", "div"])
        name = ""
        if parent:
            name = re.sub(r"\s+", " ", parent.get_text(" ", strip=True)).strip()
            name = re.sub(r"\d{4}.*", "", name).strip()
        if not name:
            name = f"Event {code}"
        events.append({"code": code, "name": name})
    seen, unique = set(), []
    for e in events:
        if e["code"] not in seen:
            seen.add(e["code"])
            unique.append(e)
    unique.sort(key=lambda x: x["code"], reverse=True)
    return unique


def parse_labs_standings(html: str, code: str = "") -> pd.DataFrame:
    soup = BeautifulSoup(html, "html.parser")
    rows = []
    for tr in soup.find_all("tr"):
        tds = tr.find_all("td")
        if len(tds) < 4:
            continue
        rank_txt = re.sub(r"[^\d]", "", tds[0].get_text(" ", strip=True))
        if not rank_txt.isdigit():
            continue
        rank = int(rank_txt)
        pa = tr.find("a", href=re.compile(r"/player/\d+"))
        player = (
            re.sub(r"\s+", " ", pa.get_text(" ", strip=True)).strip()
            if pa
            else re.sub(r"\s+", " ", tds[1].get_text(" ", strip=True)).strip()
        )
        pid = page_url = list_url = ""
        if pa and pa.get("href"):
            m = re.search(r"/player/(\d+)", pa["href"])
            if m:
                pid = m.group(1)
                if code:
                    page_url = f"{LABS_BASE}/{code}/player/{pid}"
                    list_url = f"{LABS_BASE}/{code}/player/{pid}/decklist"
        country = ""
        flag = tr.find("img", src=re.compile(r"flags/", re.I)) or tr.find(
            "img", alt=re.compile(r"^[A-Z]{2,3}$")
        )
        if flag:
            country = (flag.get("alt") or "").strip()
        texts = [re.sub(r"\s+", " ", td.get_text(" ", strip=True)).strip() for td in tds]
        points = record = opw = oopw = status = None
        for t in texts[2:]:
            if t.isdigit() and points is None and int(t) <= 200:
                points = int(t)
            elif re.search(r"\d+\s*-\s*\d+\s*-\s*\d+", t) and not record:
                m = re.search(r"(\d+\s*-\s*\d+\s*-\s*\d+)", t)
                record = re.sub(r"\s+", " ", m.group(1)).strip()
                extra = re.sub(r"\d+\s*-\s*\d+\s*-\s*\d+", "", t).strip()
                if extra and not re.fullmatch(r"[\d\.%\s\-]+", extra):
                    status = extra
            elif re.fullmatch(r"\d+(?:\.\d+)?%", t):
                if not opw:
                    opw = t
                elif not oopw:
                    oopw = t
        deck = _extract_deck(tds[-1]) or _extract_deck(tr) or "Unknown"
        rows.append(
            {
                "rank": rank,
                "player_id": pid,
                "player": player,
                "country": country,
                "points": points,
                "record": record or "",
                "status": status or "",
                "opw": opw or "",
                "oopw": oopw or "",
                "deck": deck,
                "player_url": page_url,
                "decklist_url": list_url,
            }
        )
    df = pd.DataFrame(rows)
    if not df.empty:
        df = df.drop_duplicates(subset=["rank", "player"]).sort_values("rank").reset_index(drop=True)
    return df


def parse_labs_decks(html: str, code: str = "") -> pd.DataFrame:
    soup = BeautifulSoup(html, "html.parser")
    rows = []
    for tr in soup.find_all("tr"):
        tds = tr.find_all("td")
        if len(tds) < 4:
            continue
        link = tr.find("a", href=re.compile(r"/decks/"))
        if not link:
            continue
        name = re.sub(r"\s+", " ", link.get_text(" ", strip=True)).strip()
        if not name:
            continue
        players = None
        for td in tds:
            txt = re.sub(r"[,\s]", "", td.get_text(" ", strip=True))
            if txt.isdigit():
                players = int(txt)
                break
        texts = [re.sub(r"\s+", " ", td.get_text(" ", strip=True)).strip() for td in tds]
        share = win = None
        w = l = t = 0
        record = ""
        for txt in texts:
            m = re.fullmatch(r"(\d+(?:\.\d+)?)%", txt)
            if m:
                v = float(m.group(1))
                if share is None:
                    share = v
                elif win is None:
                    win = v
            m2 = re.search(r"(\d+)\s*-\s*(\d+)\s*-\s*(\d+)", txt)
            if m2:
                w, l, t = map(int, m2.groups())
                record = f"{w} - {l} - {t}"
        rows.append(
            {
                "labs_code": code,
                "deck": name,
                "players": players,
                "share_%": share,
                "record": record,
                "wins": w,
                "losses": l,
                "ties": t,
                "win_%": win,
                "labs_url": urljoin(LABS_BASE, link["href"]),
            }
        )
    return pd.DataFrame(rows)


def parse_labs_player_matches(html: str, event_code: str = "") -> tuple[dict, pd.DataFrame]:
    soup = BeautifulSoup(html, "html.parser")
    raw_title = soup.title.get_text(" ", strip=True) if soup.title else ""
    player_name = re.sub(r"\s+", " ", raw_title.split("–")[0]).strip()
    main_el = soup.find("main") or soup
    header_text = re.sub(r"\s+", " ", main_el.get_text(" ", strip=True))
    m_place = re.search(r"(\d+(?:st|nd|rd|th)\s+place\s*\([^)]+\))", header_text, flags=re.I)
    placement = m_place.group(1) if m_place else ""
    player_deck = ""
    for img in main_el.find_all("img"):
        src = (img.get("src") or "").lower()
        alt = (img.get("alt") or "").strip()
        if "pokemon/" in src and alt and not re.fullmatch(r"[A-Z]{2,3}", alt):
            player_deck = alt
            break
    has_decklist = bool(soup.find("a", href=re.compile(r"/player/\d+/decklist")))
    matches = []
    for tr in soup.find_all("tr"):
        tds = tr.find_all("td")
        if len(tds) < 3:
            continue
        round_txt = re.sub(r"\s+", " ", tds[0].get_text(" ", strip=True)).strip()
        if not round_txt:
            continue
        opp_a = tr.find("a", href=re.compile(r"/player/\d+"))
        opp_name = opp_id = opp_url = ""
        if opp_a:
            opp_name = re.sub(r"\s+", " ", opp_a.get_text(" ", strip=True)).strip()
            m = re.search(r"/player/(\d+)", opp_a.get("href", ""))
            if m:
                opp_id = m.group(1)
                if event_code:
                    opp_url = f"{LABS_BASE}/{event_code}/player/{opp_id}"
        row_txt = re.sub(r"\s+", " ", tr.get_text(" ", strip=True)).strip()
        if not opp_name:
            opp_name = "BYE" if "bye" in row_txt.lower() else re.sub(r"\s+", " ", tds[1].get_text(" ", strip=True)).strip()
        opp_country = ""
        opp_decks = []
        for img in tr.find_all("img"):
            alt = (img.get("alt") or "").strip()
            src = (img.get("src") or "").lower()
            if re.fullmatch(r"[A-Z]{2,3}", alt) and "flags/" in src:
                opp_country = alt
            elif alt and "pokemon/" in src and not re.fullmatch(r"[A-Z]{2,3}", alt):
                opp_decks.append(alt)
        opp_deck = " / ".join(dict.fromkeys(opp_decks))
        opp_record = result = ""
        for td in tds[1:]:
            t = re.sub(r"\s+", " ", td.get_text(" ", strip=True)).strip()
            if re.fullmatch(r"[WLT]|Win|Loss|Tie|BYE", t, flags=re.I):
                result = t.upper()
            elif re.search(r"\b\d+\s*-\s*\d+\s*-\s*\d+\b", t) and not opp_record:
                m = re.search(r"(\d+\s*-\s*\d+\s*-\s*\d+)", t)
                opp_record = re.sub(r"\s+", " ", m.group(1)).strip()
        if not result:
            m = re.search(r"\b(W|L|T|Win|Loss|Tie)\b", row_txt)
            if m:
                result = m.group(1).upper()
        matches.append(
            {
                "Round": round_txt,
                "Opponent": opp_name,
                "Country": opp_country,
                "Opp_ID": opp_id,
                "Opp_Record": opp_record,
                "Opp_Deck": opp_deck,
                "Result": result,
                "Opp_URL": opp_url,
            }
        )
    info = {
        "player_name": player_name,
        "placement": placement,
        "deck": player_deck,
        "has_decklist": has_decklist,
    }
    return info, pd.DataFrame(matches)


def parse_labs_pairings(html: str) -> tuple[list[str], pd.DataFrame]:
    soup = BeautifulSoup(html, "html.parser")
    rounds = []
    for el in soup.find_all(["a", "button", "span", "div"]):
        txt = re.sub(r"\s+", " ", el.get_text(" ", strip=True)).strip()
        if re.fullmatch(r"\d{1,2}", txt):
            val = int(txt)
            if 1 <= val <= 30:
                rounds.append(str(val))
    rounds = sorted(dict.fromkeys(rounds), key=int)
    rows = []
    for tr in soup.find_all("tr"):
        tds = tr.find_all("td")
        if len(tds) < 3:
            continue
        table_txt = re.sub(r"\s+", " ", tds[0].get_text(" ", strip=True)).strip()
        table_num = int(re.sub(r"[^\d]", "", table_txt)) if re.search(r"\d+", table_txt) else len(rows) + 1
        links = tr.find_all("a", href=re.compile(r"/player/\d+"))
        p1 = re.sub(r"\s+", " ", links[0].get_text(" ", strip=True)).strip() if len(links) >= 1 else ""
        p2 = re.sub(r"\s+", " ", links[1].get_text(" ", strip=True)).strip() if len(links) >= 2 else ""
        if not p1:
            cells = [re.sub(r"\s+", " ", td.get_text(" ", strip=True)).strip() for td in tds[1:] if td.get_text(strip=True)]
            if cells:
                p1 = cells[0]
            if len(cells) >= 2:
                p2 = cells[1]
        decks = []
        for img in tr.find_all("img"):
            alt = (img.get("alt") or "").strip()
            src = (img.get("src") or "").lower()
            if "pokemon/" in src and alt and not re.fullmatch(r"[A-Z]{2,3}", alt):
                decks.append(alt)
        p1_deck = decks[0] if len(decks) >= 1 else ""
        p2_deck = decks[1] if len(decks) >= 2 else ""
        result = ""
        for td in tds:
            txt = re.sub(r"\s+", " ", td.get_text(" ", strip=True)).strip()
            if re.search(r"\b(\d+\s*-\s*\d+\s*-\s*\d+|W|L|T|Win|Loss|Tie|BYE)\b", txt, flags=re.I):
                if txt not in {p1, p2, table_txt}:
                    result = txt
        if p1 or p2:
            rows.append(
                {
                    "table": table_num,
                    "player_1": p1,
                    "deck_1": p1_deck,
                    "player_2": p2 or "BYE",
                    "deck_2": p2_deck,
                    "result": result,
                }
            )
    return rounds, pd.DataFrame(rows)


def parse_labs_archetype_players(html: str) -> pd.DataFrame:
    soup = BeautifulSoup(html, "html.parser")
    rows = []
    for tr in soup.find_all("tr"):
        tds = tr.find_all("td")
        if len(tds) < 4:
            continue
        pa = tr.find("a", href=re.compile(r"/player/\d+$"))
        da = tr.find("a", href=re.compile(r"/player/\d+/decklist"))
        if not pa:
            continue
        rank_txt = re.sub(r"[^\d]", "", tds[0].get_text(" ", strip=True))
        rank = int(rank_txt) if rank_txt.isdigit() else None
        player = re.sub(r"\s+", " ", pa.get_text(" ", strip=True)).strip()
        country = ""
        flag = tr.find("img", alt=True)
        if flag and re.fullmatch(r"[A-Z]{2,3}", flag.get("alt", "").strip()):
            country = flag["alt"].strip()
        points = record = ""
        for td in tds[2:]:
            t = re.sub(r"\s+", " ", td.get_text(" ", strip=True)).strip()
            if t.isdigit() and not points:
                points = t
            elif re.search(r"\d+\s*-\s*\d+\s*-\s*\d+", t):
                record = t
        list_url = urljoin(LABS_BASE, da["href"]) if da else ""
        rows.append(
            {
                "rank": rank,
                "player": player,
                "country": country,
                "points": int(points) if points.isdigit() else None,
                "record": record,
                "decklist_url": list_url,
            }
        )
    return pd.DataFrame(rows)


def parse_labs_player_decklist(html: str) -> tuple[str, pd.DataFrame, str]:
    soup = BeautifulSoup(html, "html.parser")
    raw_title = soup.title.get_text(" ", strip=True) if soup.title else "Player Decklist"
    title = re.sub(r"\s+", " ", raw_title.split("–")[0]).strip()
    cards, seen = [], set()
    for a in soup.find_all("a", href=re.compile(r"/cards/")):
        imgs = a.find_all("img")
        if not imgs:
            continue
        card_name = image_url = ""
        qty = None
        for img in imgs:
            src = (img.get("src") or img.get("data-src") or "").strip()
            alt = (img.get("alt") or img.get("title") or "").strip()
            m = re.search(r"/decklist/(\d{1,2})\.(?:png|jpg|webp)", src, flags=re.I)
            if m:
                qty = int(m.group(1))
                continue
            if re.fullmatch(r"\d{1,2}", alt):
                val = int(alt)
                if 1 <= val <= 60:
                    qty = val
                    continue
            if src and alt and not card_name:
                card_name = re.sub(r"\s+", " ", alt).strip()
                image_url = urljoin(LABS_BASE, src)
        if qty is None:
            qty = 1
        set_code = card_num = ""
        m = re.search(r"/cards/([A-Za-z0-9]+)/([A-Za-z0-9]+)", a.get("href", ""))
        if m:
            set_code, card_num = m.group(1).upper(), m.group(2)
        if card_name and 1 <= qty <= 60:
            key = (card_name, set_code, card_num, qty)
            if key not in seen:
                seen.add(key)
                raw_line = f"{qty} {card_name}" + (f" {set_code} {card_num}" if set_code and card_num else "")
                cards.append(
                    {
                        "section": "Cards",
                        "count": qty,
                        "card_name": card_name,
                        "raw_line": raw_line,
                        "image_url": image_url,
                    }
                )
    df = pd.DataFrame(cards)
    if not df.empty:
        df["section"] = df["card_name"].apply(lambda n: "Energy" if "energy" in n.lower() else "Cards")
        raw_text = "\n".join(df["raw_line"].tolist())
    else:
        raw_text = ""
    return title, df, raw_text


def analyze_target(df: pd.DataFrame, keywords: list[str]) -> pd.DataFrame:
    if df.empty or not keywords:
        return pd.DataFrame()
    rows = []
    for kw in keywords:
        k = kw.strip()
        if not k:
            continue
        sub = df[df["deck"].astype(str).str.contains(k, case=False, na=False)].copy()
        players = int(sub["players"].dropna().sum()) if "players" in sub.columns else 0
        share = round(float(sub["share_%"].dropna().sum()), 2) if "share_%" in sub.columns else 0.0
        w = int(sub["wins"].sum()) if "wins" in sub.columns else 0
        l = int(sub["losses"].sum()) if "losses" in sub.columns else 0
        t = int(sub["ties"].sum()) if "ties" in sub.columns else 0
        total = w + l + t
        decided = w + l
        adj = round(((w + 0.5 * t) / total) * 100, 2) if total > 0 else None
        pure = round((w / decided) * 100, 2) if decided > 0 else None
        matched = ", ".join(dict.fromkeys(sub["deck"].tolist()))
        rows.append(
            {
                "目標牌組": k,
                "符合變體數": len(sub),
                "合計人數": players,
                "合計佔比 (%)": share,
                "合計戰績 (W-L-T)": f"{w} - {l} - {t}",
                "勝率含和 (%)": adj,
                "純勝負勝率 (%)": pure,
                "包含牌組": matched,
            }
        )
    return pd.DataFrame(rows)


# ========================= City League =========================
@st.cache_data(ttl=1800, show_spinner=False)
def fetch_city_list(max_pages: int = 4) -> pd.DataFrame:
    rows = []
    for page in range(1, max_pages + 1):
        url = f"{MAIN_BASE}/tournaments/jp" if page == 1 else f"{MAIN_BASE}/tournaments/jp?page={page}"
        html, err = fetch_html(url)
        if err or not html:
            break
        soup = BeautifulSoup(html, "html.parser")
        for a in soup.find_all("a", href=re.compile(r"/tournaments/jp/\d+")):
            href = a.get("href", "")
            tid = href.rstrip("/").split("/")[-1]
            if not tid.isdigit():
                continue
            text = re.sub(r"\s+", " ", a.get_text(" ", strip=True)).strip()
            parent = a.find_parent("tr") or a.find_parent("div")
            full = re.sub(r"\s+", " ", parent.get_text(" ", strip=True)) if parent else text
            rows.append({"id": tid, "url": urljoin(MAIN_BASE, href), "text": text, "raw": full})
    df = pd.DataFrame(rows).drop_duplicates(subset=["id"])
    return df.sort_values("id", ascending=False).reset_index(drop=True)


def parse_city_tournament(html: str, tid: str = "") -> pd.DataFrame:
    soup = BeautifulSoup(html, "html.parser")
    rows = []
    for tr in soup.find_all("tr"):
        tds = tr.find_all("td")
        if len(tds) < 2:
            continue
        rank_txt = re.sub(r"[^\d]", "", tds[0].get_text(strip=True))
        if not rank_txt.isdigit():
            continue
        rank = int(rank_txt)
        pa = tr.find("a", href=re.compile(r"/players/jp/"))
        player = re.sub(r"\s+", " ", pa.get_text(" ", strip=True)).strip() if pa else ""
        names = []
        for img in tr.find_all("img"):
            src = (img.get("src") or "").lower()
            alt = (img.get("alt") or "").strip()
            if "pokemon/" in src and alt and not re.fullmatch(r"[A-Z]{2,3}", alt):
                names.append(alt)
        deck = " / ".join(dict.fromkeys(names)) if names else "Unknown"
        la = tr.find("a", href=re.compile(r"/decks/list/jp/\d+"))
        list_url = urljoin(MAIN_BASE, la["href"]) if la else ""
        rows.append(
            {
                "rank": rank,
                "player": player,
                "deck": deck,
                "decklist_url": list_url,
                "tournament_id": tid,
            }
        )
    return pd.DataFrame(rows)


@st.cache_data(ttl=3600, show_spinner=False)
def aggregate_city_meta(ids: list[str], max_workers: int = 7) -> tuple[pd.DataFrame, pd.DataFrame]:
    """回傳 (meta 統計表, 全部選手明細 all_players)。"""
    results = []

    def job(tid: str):
        html, err = fetch_html(f"{MAIN_BASE}/tournaments/jp/{tid}")
        if err or not html:
            return None
        return parse_city_tournament(html, tid)

    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        futs = {ex.submit(job, tid): tid for tid in ids}
        for fut in as_completed(futs):
            df = fut.result()
            if df is not None and not df.empty:
                results.append(df)
    if not results:
        return pd.DataFrame(), pd.DataFrame()
    all_df = pd.concat(results, ignore_index=True)
    meta = (
        all_df.groupby("deck")
        .agg(
            top_count=("rank", "count"),
            tournaments=("tournament_id", "nunique"),
            with_list=("decklist_url", lambda s: int((s != "").sum())),
        )
        .reset_index()
        .sort_values("top_count", ascending=False)
    )
    total = meta["top_count"].sum()
    meta["share_%"] = (meta["top_count"] / total * 100).round(2) if total else 0
    return meta, all_df


def parse_main_site_decklist(html: str) -> tuple[str, pd.DataFrame, str]:
    """解析 limitlesstcg.com/decks/list/jp/... 主站卡表（City League 用）。

    主站在 div.decklist-card 上提供 data-name / data-image / data-set / data-number。
    真正卡圖在 data-image，不是 series 縮寫圖（.set img）。
    """
    soup = BeautifulSoup(html, "html.parser")
    raw_title = soup.title.get_text(" ", strip=True) if soup.title else "City League Decklist"
    title = re.sub(r"\s+", " ", raw_title.split("–")[0]).strip()

    cards, seen = [], set()
    for card_el in soup.select("div.decklist-card"):
        count_el = card_el.select_one("span.card-count")
        qty_txt = count_el.get_text(strip=True) if count_el else ""
        if not qty_txt.isdigit():
            continue
        qty = int(qty_txt)
        if not (1 <= qty <= 60):
            continue

        card_name = (card_el.get("data-name") or "").strip()
        if not card_name:
            name_el = card_el.select_one("span.card-name")
            if name_el:
                card_name = name_el.get_text(strip=True)
        if not card_name:
            continue

        # 真正卡圖：data-image（把 _XS 換成 _MD 提升拼圖清晰度）
        image_url = (card_el.get("data-image") or "").strip()
        if image_url:
            image_url = re.sub(r"_XS\.(png|jpg|webp)$", r"_MD.\1", image_url, flags=re.I)

        set_code = (card_el.get("data-set") or "").strip()
        card_num = (card_el.get("data-number") or "").strip()
        card_type = (card_el.get("data-type") or "").strip().lower()

        key = (card_name, set_code, card_num, qty)
        if key in seen:
            continue
        seen.add(key)

        if card_type == "energy" or "energy" in card_name.lower():
            section = "Energy"
        elif card_type in {"trainer", "item", "supporter", "stadium", "tool"}:
            section = "Trainer"
        elif card_type == "pokemon":
            section = "Pokémon"
        else:
            section = "Cards"

        raw_line = f"{qty} {card_name}"
        if set_code and card_num:
            raw_line += f" {set_code} {card_num}"

        cards.append(
            {
                "section": section,
                "count": qty,
                "card_name": card_name,
                "raw_line": raw_line,
                "image_url": image_url,
            }
        )

    df = pd.DataFrame(cards)
    raw_text = "\n".join(df["raw_line"].tolist()) if not df.empty else ""
    return title, df, raw_text


# ========================= Deck 解析與模擬 =========================
def parse_ptcgl(raw: str, custom_img: str = "") -> pd.DataFrame:
    rows = []
    section = "Cards"
    for line in raw.splitlines():
        s = line.strip()
        if not s:
            continue
        if re.match(r"^(pok[eé]mon|trainer|energy)\s*(?::\s*\d+)?\s*$", s, flags=re.I):
            low = s.lower()
            section = "Pokémon" if low.startswith("pok") else "Trainer" if low.startswith("tra") else "Energy"
            continue
        m = re.match(r"^(\d{1,2})\s+(.+)$", s)
        if m:
            qty = int(m.group(1))
            rest = m.group(2).strip()
            name = re.sub(r"\s+[A-Z]{2,4}\s+\d+[a-zA-Z]*$", "", rest).strip() or rest
            img = ""
            if custom_img.strip():
                img = custom_img.strip().replace("{card_name}", quote_plus(name))
            rows.append(
                {
                    "section": section,
                    "count": qty,
                    "card_name": name,
                    "raw_line": s,
                    "image_url": img,
                }
            )
    return pd.DataFrame(rows)


def hypergeom_at_least(deck_size: int, copies: int, draws: int) -> float:
    if copies <= 0 or draws <= 0 or deck_size <= 0:
        return 0.0
    if copies >= deck_size or draws > deck_size - copies:
        return 100.0
    none = math.comb(deck_size - copies, draws) / math.comb(deck_size, draws)
    return round((1.0 - none) * 100.0, 2)


def build_deck_list(df: pd.DataFrame) -> list[str]:
    cards = []
    for _, r in df.iterrows():
        name = str(r["card_name"]).strip()
        cnt = int(r["count"])
        cards.extend([name] * cnt)
    return cards


def simulate_opening(deck: list[str], n_sim: int = 6000, max_mull: int = 3) -> dict:
    if len(deck) < 7:
        return {"error": "牌組少於 7 張"}

    def is_pokemon(card: str) -> bool:
        low = card.lower()
        bad = [
            "energy", "ball", "switch", "research", "boss", "judge", "nest",
            "ultra", "quick", "rare candy", "supporter", "stadium", "tool",
            "poffin", "stretcher", "rod", "vacuum", "cologne", "rope",
        ]
        if any(x in low for x in bad):
            return False
        return True

    mulls, has_pkmn = [], 0
    for _ in range(n_sim):
        current = deck[:]
        random.shuffle(current)
        hand = current[:7]
        remaining = current[7:]
        m = 0
        while m < max_mull and not any(is_pokemon(c) for c in hand):
            m += 1
            remaining = remaining + hand
            random.shuffle(remaining)
            hand = remaining[:7]
            remaining = remaining[7:]
        mulls.append(m)
        if any(is_pokemon(c) for c in hand):
            has_pkmn += 1
    return {
        "sims": n_sim,
        "avg_mulligan": round(sum(mulls) / n_sim, 3),
        "mulligan_0_pct": round(mulls.count(0) / n_sim * 100, 2),
        "mulligan_1_pct": round(mulls.count(1) / n_sim * 100, 2),
        "mulligan_2plus_pct": round(sum(1 for x in mulls if x >= 2) / n_sim * 100, 2),
        "has_pokemon_pct": round(has_pkmn / n_sim * 100, 2),
    }


def combo_prob(deck: list[str], required: dict[str, int], draws: int = 7, n_sim: int = 8000) -> float:
    if not deck or draws > len(deck):
        return 0.0
    success = 0
    for _ in range(n_sim):
        hand = random.sample(deck, draws)
        cnt = Counter(hand)
        ok = True
        for card, need in required.items():
            have = sum(v for k, v in cnt.items() if card.lower() in k.lower())
            if have < need:
                ok = False
                break
        if ok:
            success += 1
    return round(success / n_sim * 100, 2)


def prize_prob(deck: list[str], card_name: str, prizes: int = 6, n_sim: int = 6000) -> float:
    if not deck:
        return 0.0
    success = 0
    for _ in range(n_sim):
        shuffled = deck[:]
        random.shuffle(shuffled)
        prize = shuffled[:prizes]
        if any(card_name.lower() in c.lower() for c in prize):
            success += 1
    return round(success / n_sim * 100, 2)


# ========================= 側邊欄 =========================
st.sidebar.title("⚙️ Limitless Full Analyzer")

mode = st.sidebar.radio(
    "主要模式",
    ["🇯🇵 日本 City League", "🏆 Labs 大型賽事", "🧪 試 Deck 模擬器"],
    index=0,
)

if mode.startswith("🇯🇵"):
    st.sidebar.subheader("City League 參數")
    max_events = st.sidebar.slider("最多彙整場次", 15, 100, 45, 5)
    st.sidebar.caption("建議 40~60 場，速度與資料量較平衡")
elif mode.startswith("🏆"):
    st.sidebar.subheader("Labs 設定")
    events = fetch_labs_events()
    if events:
        labels = [f"{e['code']} | {e['name'][:32]}" for e in events]
        idx = st.sidebar.selectbox("選擇賽事", range(len(events)), format_func=lambda i: labels[i])
        event_code = events[idx]["code"]
    else:
        event_code = st.sidebar.text_input("賽事代碼", "0080").strip()
    division = st.sidebar.radio("Division", ["Masters", "Seniors", "Juniors"], horizontal=True)
    div_suffix = {"Masters": "", "Seniors": "/SR", "Juniors": "/JR"}[division]
    round_param = st.sidebar.text_input("Pairings 回合（留空=預設）", "").strip()
    st.sidebar.divider()
    st.sidebar.subheader("🎯 目標牌組關鍵字")
    target_raw = st.sidebar.text_area(
        "每行一個",
        value="dragapult\ndhelmise\nalakazam\nslowking\ncrustle\nn's zoroark",
        height=120,
    )
    target_keywords = [
        line.strip()
        for part in target_raw.splitlines()
        for line in part.split(",")
        if line.strip()
    ]
else:
    event_code = ""
    division = "Masters"
    div_suffix = ""
    round_param = ""
    target_keywords = []
    max_events = 45

st.sidebar.divider()
st.sidebar.subheader("🖼️ 拼圖設定")
grid_cols = st.sidebar.slider("每列張數", 4, 10, 8)
custom_img_tmpl = st.sidebar.text_input("自訂卡圖範本（選填）", "", placeholder="https://.../{card_name}.png")

st.sidebar.divider()
st.sidebar.subheader("💾 本機資料庫")
ensure_data_dirs()
st.sidebar.caption(f"存檔位置：`{DATA_DIR}`")
auto_save = st.sidebar.checkbox("抓取後自動存檔", value=True)

# 一鍵載入最新 City 彙整
city_meta_latest = DATA_CITY / "city_meta_latest.csv"
city_players_latest = DATA_CITY / "city_players_latest.csv"
if city_meta_latest.exists() and city_players_latest.exists():
    st.sidebar.success("有本機 City Meta 存檔")
    if st.sidebar.button("📂 載入最新 City Meta"):
        st.session_state["city_meta"] = load_dataframe(city_meta_latest)
        st.session_state["city_all_players"] = load_dataframe(city_players_latest)
        st.session_state["city_data_source"] = f"本機 {city_meta_latest.name}"
        st.sidebar.info("已載入本機 City Meta")
        st.rerun()
else:
    st.sidebar.caption("尚無 City Meta 本機檔（彙整後會自動產生）")

# 列出可選的歷史存檔
with st.sidebar.expander("📁 選擇歷史存檔"):
    meta_files = [p for p in list_saved_files(DATA_CITY, "city_meta_*.csv") if "latest" not in p.name]
    if meta_files:
        labels = [f"{p.name} ({datetime.fromtimestamp(p.stat().st_mtime).strftime('%m-%d %H:%M')})" for p in meta_files[:20]]
        pick = st.selectbox("City Meta 歷史", range(len(labels)), format_func=lambda i: labels[i], key="hist_meta")
        if st.button("載入此歷史 Meta"):
            mp = meta_files[pick]
            # 對應 players 檔：用相同時間戳
            stamp = mp.name.replace("city_meta_", "").replace(".csv", "")
            pp = DATA_CITY / f"city_players_{stamp}.csv"
            st.session_state["city_meta"] = load_dataframe(mp)
            st.session_state["city_all_players"] = load_dataframe(pp) if pp.exists() else pd.DataFrame()
            st.session_state["city_data_source"] = f"本機 {mp.name}"
            st.rerun()
    else:
        st.caption("沒有歷史 Meta 檔")

    deck_csvs = list_saved_files(DATA_DECKS, "*.csv")[:15]
    if deck_csvs:
        dlabels = [p.name for p in deck_csvs]
        dpick = st.selectbox("已存卡表", range(len(dlabels)), format_func=lambda i: dlabels[i], key="hist_deck")
        if st.button("載入此卡表到模擬器"):
            st.session_state["loaded_deck_csv"] = str(deck_csvs[dpick])
            st.info("已記錄卡表路徑，請切到「試 Deck 模擬器」使用")
    else:
        st.caption("尚未儲存任何卡表")

if st.sidebar.button("🔄 清除記憶體快取（不動本機檔）"):
    st.cache_data.clear()
    for k in list(st.session_state.keys()):
        del st.session_state[k]
    st.rerun()

# ========================= 主畫面 =========================
st.title("🃏 Limitless Full Analyzer")
st.caption("Labs 大型賽事 ｜ 日本 City League 彙整 ｜ 試 Deck 模擬器 ｜ 本機自動存檔")

# ---------- 日本 City League ----------
if mode.startswith("🇯🇵"):
    st.header("🇯🇵 日本 City League")
    with st.spinner("抓取近期 City League 列表..."):
        df_list = fetch_city_list(max_pages=4)
    if df_list.empty:
        st.error("無法取得 City League 列表，請稍後再試")
        st.stop()
    st.success(f"已載入 {len(df_list)} 場近期賽事")
    selected_ids = df_list["id"].head(max_events).tolist()

    tab_meta, tab_deck, tab_single, tab_list = st.tabs(
        ["📊 彙整 Meta（最有用）", "📋 選牌組看 Decklist", "🏟️ 單場賽事", "📋 賽事列表"]
    )

    with tab_meta:
        st.subheader(f"彙整最近最多 {max_events} 場 City League Meta")
        st.info("會平行抓取多場 Top cut 牌組，第一次可能需要 20~50 秒。彙整後可到「選牌組看 Decklist」查看卡表。")
        col_btn1, col_btn2 = st.columns([1, 1])
        with col_btn1:
            do_agg = st.button("🚀 開始彙整 Meta（並可自動存檔）", type="primary")
        with col_btn2:
            if st.button("📂 載入本機最新 Meta"):
                if city_meta_latest.exists():
                    st.session_state["city_meta"] = load_dataframe(city_meta_latest)
                    st.session_state["city_all_players"] = load_dataframe(city_players_latest)
                    st.session_state["city_data_source"] = "本機 latest"
                    st.success("已從本機載入最新 City Meta")
                    st.rerun()
                else:
                    st.warning("尚無本機檔，請先彙整一次")

        if do_agg:
            with st.spinner("平行抓取中，請稍候..."):
                meta, all_players = aggregate_city_meta(selected_ids)
            if meta.empty:
                st.warning("沒有成功解析到資料")
            else:
                st.session_state["city_meta"] = meta
                st.session_state["city_all_players"] = all_players
                st.session_state["city_data_source"] = "線上抓取"
                saved_msg = ""
                if auto_save:
                    p1 = save_dataframe(meta, DATA_CITY, "city_meta")
                    p2 = save_dataframe(all_players, DATA_CITY, "city_players")
                    save_dataframe(df_list, DATA_CITY, "city_list")
                    saved_msg = f" ｜ 已存本機：`{p1.name if p1 else '-'}`"
                st.success(
                    f"彙整完成！共統計到 {int(meta['top_count'].sum())} 個 Top 名次，"
                    f"其中有 Decklist 的約 {int(meta['with_list'].sum())} 份{saved_msg}"
                )
        if "city_meta" in st.session_state:
            meta = st.session_state["city_meta"]
            src = st.session_state.get("city_data_source", "")
            if src:
                st.caption(f"目前資料來源：{src}")
            c1, c2 = st.columns([1.15, 1.25])
            with c1:
                show_n = st.slider("顯示 Top N", 10, 50, 25)
                fig = px.bar(
                    meta.head(show_n).iloc[::-1],
                    x="top_count",
                    y="deck",
                    orientation="h",
                    text="top_count",
                    title="City League 牌組出現次數",
                )
                fig.update_layout(height=560, margin=dict(l=8, r=8, t=40, b=8))
                st.plotly_chart(fig, use_container_width=True)
            with c2:
                st.dataframe(meta, use_container_width=True, height=560)
                st.download_button(
                    "📥 下載彙整 Meta Excel",
                    data=to_excel_bytes(
                        {
                            "City_Meta": meta,
                            "All_Players": st.session_state.get("city_all_players", pd.DataFrame()),
                        }
                    ),
                    file_name=f"city_meta_{datetime.now().strftime('%Y%m%d')}.xlsx",
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
                if st.button("💾 手動再存一次到本機"):
                    p1 = save_dataframe(meta, DATA_CITY, "city_meta")
                    p2 = save_dataframe(
                        st.session_state.get("city_all_players", pd.DataFrame()),
                        DATA_CITY,
                        "city_players",
                    )
                    st.success(f"已存：{p1}")

    with tab_deck:
        st.subheader("🔍 從 City League 挑選牌組 → 選手 → Decklist")
        st.caption("需先在「彙整 Meta」分頁完成彙整，才會有可選的牌組與選手列表。")

        if "city_all_players" not in st.session_state or st.session_state["city_all_players"].empty:
            st.info("請先到「📊 彙整 Meta」點「開始彙整 Meta」。")
        else:
            all_p = st.session_state["city_all_players"]
            meta = st.session_state.get("city_meta", pd.DataFrame())

            # 只顯示有至少一份 decklist 的牌組，優先用 meta 排序
            decks_with_list = (
                all_p[all_p["decklist_url"] != ""]
                .groupby("deck")
                .size()
                .reset_index(name="list_count")
                .sort_values("list_count", ascending=False)
            )
            if decks_with_list.empty:
                st.warning("彙整結果中目前沒有公開 Decklist 連結。")
            else:
                # 合併 meta 的 top_count 方便顯示
                if not meta.empty:
                    decks_with_list = decks_with_list.merge(
                        meta[["deck", "top_count", "share_%"]], on="deck", how="left"
                    )
                else:
                    decks_with_list["top_count"] = decks_with_list["list_count"]
                    decks_with_list["share_%"] = None

                c1, c2 = st.columns([1.1, 1.4])
                with c1:
                    deck_options = [
                        f"{r['deck']}（Top {int(r.get('top_count') or 0)}｜公開卡表 {int(r['list_count'])}）"
                        for _, r in decks_with_list.iterrows()
                    ]
                    d_idx = st.selectbox(
                        "1️⃣ 選擇牌組（Archetype）",
                        range(len(deck_options)),
                        format_func=lambda i: deck_options[i],
                        key="city_deck_pick",
                    )
                    chosen_deck_name = decks_with_list.iloc[d_idx]["deck"]

                players_of_deck = all_p[
                    (all_p["deck"] == chosen_deck_name) & (all_p["decklist_url"] != "")
                ].reset_index(drop=True)

                with c2:
                    if players_of_deck.empty:
                        st.info("此牌組沒有公開 Decklist")
                        chosen_city_player = None
                    else:
                        p_opts = [
                            f"#{r['rank']} | {r['player']} | 賽事 {r['tournament_id']}"
                            for _, r in players_of_deck.iterrows()
                        ]
                        p_idx = st.selectbox(
                            f"2️⃣ 選擇選手 Decklist（共 {len(players_of_deck)} 份公開卡表）",
                            range(len(p_opts)),
                            format_func=lambda i: p_opts[i],
                            key="city_player_pick",
                        )
                        chosen_city_player = players_of_deck.iloc[p_idx]

                if chosen_city_player is not None:
                    dl_url = chosen_city_player["decklist_url"]
                    st.markdown(
                        f"**選手：** {chosen_city_player['player']} ｜ "
                        f"**排名：** #{chosen_city_player['rank']} ｜ "
                        f"**牌組：** {chosen_city_player['deck']} ｜ "
                        f"[原始 Decklist]({dl_url})"
                    )
                    dl_html, dl_err = fetch_html(dl_url)
                    if dl_err:
                        st.error(dl_err)
                    elif dl_html:
                        title, df_cards, raw_text = parse_main_site_decklist(dl_html)
                        if not df_cards.empty:
                            total_c = int(df_cards["count"].sum())
                            st.success(f"已載入：**{title}**（共 **{total_c}** 張）")
                            if auto_save:
                                saved = save_decklist_snapshot(
                                    title, df_cards, "city", str(chosen_city_player["player"])
                                )
                                if saved:
                                    st.caption(f"已自動存卡表：`{saved.name}`")
                            vl, vr = st.columns([1.45, 1])
                            with vl:
                                with st.spinner("合成卡表拼圖中..."):
                                    grid_img = render_deck_grid(df_cards, cols=grid_cols)
                                st.image(
                                    grid_img,
                                    caption=f"{title}（每列 {grid_cols} 張）",
                                    use_container_width=True,
                                )
                                buf = io.BytesIO()
                                grid_img.save(buf, format="PNG")
                                safe_name = re.sub(r"[^\w\-]+", "_", str(chosen_city_player["player"]))[:40]
                                st.download_button(
                                    "📥 下載拼圖 PNG",
                                    data=buf.getvalue(),
                                    file_name=f"city_decklist_{safe_name}.png",
                                    mime="image/png",
                                )
                            with vr:
                                st.markdown("**卡表明細**")
                                st.dataframe(
                                    df_cards[["count", "card_name"]],
                                    use_container_width=True,
                                    height=460,
                                )
                                st.text_area("可複製文字", value=raw_text, height=180)
                                if st.button("💾 儲存此卡表到本機", key="save_city_dl"):
                                    p = save_decklist_snapshot(
                                        title, df_cards, "city", str(chosen_city_player["player"])
                                    )
                                    st.success(f"已存：{p}")
                        else:
                            st.info("無法自動拆出卡表，請直接點上方連結到 Limitless 查看。")

    with tab_single:
        st.subheader("單場 City League")
        opts = [f"{r['id']} | {r['text'][:55]}" for _, r in df_list.head(80).iterrows()]
        sel = st.selectbox("選擇賽事", range(len(opts)), format_func=lambda i: opts[i], key="city_single_sel")
        tid = df_list.iloc[sel]["id"]
        turl = df_list.iloc[sel]["url"]
        st.markdown(f"[原始頁面]({turl})")
        html, err = fetch_html(turl)
        if err:
            st.error(err)
        else:
            df_t = parse_city_tournament(html, tid)
            if df_t.empty:
                st.info("此場沒有可解析的排名")
            else:
                st.dataframe(
                    df_t[["rank", "player", "deck", "decklist_url"]],
                    use_container_width=True,
                    height=420,
                )
                st.download_button(
                    "📥 下載此場",
                    data=to_excel_bytes({"Tournament": df_t}),
                    file_name=f"city_{tid}.xlsx",
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
                with_list = df_t[df_t["decklist_url"] != ""].reset_index(drop=True)
                if not with_list.empty:
                    st.markdown("#### 有公開 Decklist 的選手（可直接看卡表拼圖）")
                    p_opts = [f"#{r['rank']} {r['player']} → {r['deck']}" for _, r in with_list.iterrows()]
                    pidx = st.selectbox(
                        "選擇選手", range(len(p_opts)), format_func=lambda i: p_opts[i], key="city_single_p"
                    )
                    chosen = with_list.iloc[pidx]
                    st.markdown(f"[前往 Decklist]({chosen['decklist_url']})")
                    if st.button("載入此選手卡表並產生拼圖", key="city_single_load"):
                        dl_html, dl_err = fetch_html(chosen["decklist_url"])
                        if dl_err:
                            st.error(dl_err)
                        elif dl_html:
                            title, df_cards, raw_text = parse_main_site_decklist(dl_html)
                            if not df_cards.empty:
                                st.session_state["city_single_cards"] = (title, df_cards, raw_text, chosen["player"])
                            else:
                                st.info("無法解析卡表")
                    if "city_single_cards" in st.session_state:
                        title, df_cards, raw_text, pname = st.session_state["city_single_cards"]
                        total_c = int(df_cards["count"].sum())
                        st.success(f"**{title}**（{pname}，共 {total_c} 張）")
                        grid_img = render_deck_grid(df_cards, cols=grid_cols)
                        st.image(grid_img, use_container_width=True)
                        st.dataframe(df_cards[["count", "card_name"]], use_container_width=True, height=300)
                        st.text_area("可複製文字", value=raw_text, height=120, key="city_single_raw")

    with tab_list:
        st.dataframe(df_list[["id", "text", "url"]].head(120), use_container_width=True, height=520)

# ---------- Labs ----------
elif mode.startswith("🏆"):
    st.header(f"🏆 Labs — {event_code} {division}")
    if not event_code:
        st.error("請選擇或輸入賽事代碼")
        st.stop()
    base = f"{LABS_BASE}/{event_code}{div_suffix}"
    standings_url = f"{base}/standings"
    pairings_url = f"{base}/pairings" + (f"?round={quote_plus(round_param)}" if round_param else "")
    metagame_url = f"{base}/decks"

    with st.spinner(f"抓取 {event_code} {division} 資料..."):
        with ThreadPoolExecutor(max_workers=3) as ex:
            f_st = ex.submit(fetch_html, standings_url)
            f_pr = ex.submit(fetch_html, pairings_url)
            f_mg = ex.submit(fetch_html, metagame_url)
            html_st, err_st = f_st.result()
            html_pr, err_pr = f_pr.result()
            html_mg, err_mg = f_mg.result()
        df_st = parse_labs_standings(html_st, f"{event_code}{div_suffix}") if html_st else pd.DataFrame()
        avail_rounds, df_pr = parse_labs_pairings(html_pr) if html_pr else ([], pd.DataFrame())
        df_mg = parse_labs_decks(html_mg, event_code) if html_mg else pd.DataFrame()
    df_target = analyze_target(df_mg, target_keywords)

    # Labs 資料自動存本機
    if auto_save:
        tag = f"{event_code}_{division}"
        if not df_st.empty:
            save_dataframe(df_st, DATA_LABS, f"standings_{tag}")
        if not df_mg.empty:
            save_dataframe(df_mg, DATA_LABS, f"metagame_{tag}")
        if not df_pr.empty:
            save_dataframe(df_pr, DATA_LABS, f"pairings_{tag}")

    k1, k2, k3, k4 = st.columns(4)
    k1.metric("Standings 人數", len(df_st))
    k2.metric("當輪 Pairings", len(df_pr))
    k3.metric("Metagame 牌組數", len(df_mg))
    k4.metric("目標關鍵字", len(target_keywords))
    if auto_save and (not df_st.empty or not df_mg.empty):
        st.caption(f"💾 已自動存 Labs 資料到 `{DATA_LABS}`（{event_code} {division}）")

    tabs = st.tabs(
        [
            "🏆 Standings & 選手歷程",
            "⚔️ 全場 Pairings",
            "📊 Metagame",
            "📋 Decklist / 拼圖",
            "🎯 我的目標牌組",
        ]
    )

    # Tab 1 Standings
    with tabs[0]:
        st.subheader(f"🏆 Standings  [{standings_url}]({standings_url})")
        if err_st:
            st.warning(err_st)
        if df_st.empty:
            st.info("目前無法解析 Standings")
        else:
            c1, c2, c3 = st.columns([1, 1, 1.3])
            with c1:
                max_r = int(df_st["rank"].max())
                top_n = st.slider("顯示 Top N", 10, max(10, max_r), min(64, max_r), 8)
            with c2:
                countries = ["全部"] + sorted(c for c in df_st["country"].dropna().unique() if c)
                sel_country = st.selectbox("國家", countries)
            with c3:
                deck_filter = st.text_input("牌組關鍵字", "")
            view = df_st[df_st["rank"] <= top_n].copy()
            if sel_country != "全部":
                view = view[view["country"] == sel_country]
            if deck_filter:
                view = view[view["deck"].str.contains(deck_filter, case=False, na=False)]
            st.dataframe(
                view[["rank", "player_id", "player", "country", "points", "record", "status", "deck", "opw", "oopw"]],
                use_container_width=True,
                height=420,
            )
            st.download_button(
                "📥 下載 Standings Excel",
                data=to_excel_bytes({"Filtered": view, "All": df_st}),
                file_name=f"standings_{event_code}_{division}.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )

        st.divider()
        st.subheader("🧑‍🤝‍🧑 選手個人逐輪對戰歷程")
        col1, col2 = st.columns([1.6, 1])
        chosen_pid = "0001"
        with col1:
            if not df_st.empty and "player_id" in df_st.columns:
                valid = df_st[df_st["player_id"] != ""].reset_index(drop=True)
                if not valid.empty:
                    labels = [
                        f"#{r['rank']} | {r['player']} ({r['country']}) | {r['deck']} | {r['record']}"
                        for _, r in valid.iterrows()
                    ]
                    idx = st.selectbox("從排名選擇選手", range(len(labels)), format_func=lambda i: labels[i])
                    chosen_pid = str(valid.iloc[idx]["player_id"])
        with col2:
            manual = st.text_input("或直接輸入 Player ID", value=chosen_pid).strip()
            if manual:
                chosen_pid = manual.zfill(4) if manual.isdigit() and len(manual) < 4 else manual
        if chosen_pid:
            player_url = f"{LABS_BASE}/{event_code}{div_suffix}/player/{chosen_pid}"
            st.markdown(f"[選手頁面連結]({player_url})")
            pm_html, pm_err = fetch_html(player_url)
            if pm_err:
                st.error(pm_err)
            elif pm_html:
                p_info, df_pm = parse_labs_player_matches(pm_html, f"{event_code}{div_suffix}")
                st_match = df_st[df_st["player_id"] == chosen_pid] if not df_st.empty else pd.DataFrame()
                rank_disp = f"#{int(st_match.iloc[0]['rank'])}" if not st_match.empty else (p_info["placement"] or "-")
                rec_disp = st_match.iloc[0]["record"] if not st_match.empty else "-"
                deck_disp = (
                    st_match.iloc[0]["deck"]
                    if not st_match.empty and st_match.iloc[0]["deck"] != "Unknown"
                    else (p_info["deck"] or "-")
                )
                m1, m2, m3, m4 = st.columns(4)
                m1.metric("選手", p_info["player_name"] or chosen_pid)
                m2.metric("排名", rank_disp)
                m3.metric("戰績", rec_disp)
                m4.metric("牌組", deck_disp)
                if not df_pm.empty:
                    if not df_st.empty:
                        rank_map = dict(zip(df_st["player_id"], df_st["rank"]))
                        df_pm["Opp_Final_Rank"] = df_pm["Opp_ID"].map(rank_map)
                    disp = [
                        c
                        for c in ["Round", "Opponent", "Country", "Opp_Final_Rank", "Opp_Record", "Opp_Deck", "Result"]
                        if c in df_pm.columns
                    ]
                    st.dataframe(df_pm[disp], use_container_width=True, height=430)
                    st.download_button(
                        f"📥 下載對戰紀錄",
                        data=to_excel_bytes({"Matches": df_pm}),
                        file_name=f"player_{event_code}_{chosen_pid}_matches.xlsx",
                        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    )
                else:
                    st.info("此選手目前沒有逐輪對戰明細")

    # Tab 2 Pairings
    with tabs[1]:
        st.subheader(f"⚔️ 全場 Pairings  [{pairings_url}]({pairings_url})")
        if avail_rounds:
            st.caption("可用回合：" + " / ".join(avail_rounds))
        if err_pr:
            st.warning(err_pr)
        if df_pr.empty:
            st.info("目前無法解析 Pairings")
        else:
            search = st.text_input("搜尋選手或牌組", "")
            view = df_pr.copy()
            if search:
                mask = (
                    view["player_1"].str.contains(search, case=False, na=False)
                    | view["player_2"].str.contains(search, case=False, na=False)
                    | view["deck_1"].str.contains(search, case=False, na=False)
                    | view["deck_2"].str.contains(search, case=False, na=False)
                )
                view = view[mask]
            st.dataframe(view, use_container_width=True, height=500)
            st.download_button(
                "📥 下載 Pairings Excel",
                data=to_excel_bytes({"Filtered": view, "All": df_pr}),
                file_name=f"pairings_{event_code}.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )

    # Tab 3 Metagame
    with tabs[2]:
        st.subheader(f"📊 Metagame  [{metagame_url}]({metagame_url})")
        if err_mg:
            st.warning(err_mg)
        if df_mg.empty:
            st.info("目前無法解析 Metagame")
        else:
            left, right = st.columns([1.1, 1.4])
            with left:
                st.markdown("**人數 Top 15**")
                top15 = df_mg.dropna(subset=["players"]).head(15)
                if not top15.empty:
                    fig = px.bar(
                        top15.iloc[::-1],
                        x="players",
                        y="deck",
                        orientation="h",
                        text="players",
                        labels={"players": "人數", "deck": "牌組"},
                    )
                    fig.update_layout(height=480, margin=dict(l=10, r=10, t=20, b=10))
                    st.plotly_chart(fig, use_container_width=True)
            with right:
                st.markdown("**完整統計**")
                st.dataframe(df_mg, use_container_width=True, height=480)
            st.download_button(
                "📥 下載 Metagame Excel",
                data=to_excel_bytes({"Metagame": df_mg}),
                file_name=f"metagame_{event_code}.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )

    # Tab 4 Decklist
    with tabs[3]:
        st.subheader("🔍 從 Labs 挑選選手查看 Decklist")
        if df_mg.empty:
            st.info("此賽事暫無 Metagame，可直接貼上 PTCGL 文字卡表")
        else:
            c1, c2 = st.columns([1.1, 1.4])
            with c1:
                options = [f"{r['deck']}（{r['players']}人｜勝率 {r['win_%']}%）" for _, r in df_mg.iterrows()]
                idx = st.selectbox("1️⃣ 選擇牌組 Archetype", range(len(options)), format_func=lambda i: options[i])
                chosen_deck = df_mg.iloc[idx]
                deck_url = chosen_deck["labs_url"]
            html_arch, _ = fetch_html(deck_url)
            df_arch = parse_labs_archetype_players(html_arch) if html_arch else pd.DataFrame()
            with c2:
                if df_arch.empty:
                    st.info("此牌組頁暫無公開選手列表")
                    chosen_player = None
                else:
                    with_list = df_arch[df_arch["decklist_url"] != ""].reset_index(drop=True)
                    if with_list.empty:
                        st.info("此牌組目前沒有公開 Decklist")
                        chosen_player = None
                    else:
                        p_opts = [
                            f"#{r['rank']} | {r['player']} ({r['country']}) | {r['record']}"
                            for _, r in with_list.iterrows()
                        ]
                        p_idx = st.selectbox(
                            f"2️⃣ 選擇選手（共 {len(with_list)} 份公開卡表）",
                            range(len(p_opts)),
                            format_func=lambda i: p_opts[i],
                        )
                        chosen_player = with_list.iloc[p_idx]
            if chosen_player is not None:
                dl_url = chosen_player["decklist_url"]
                st.markdown(f"[原始 Decklist 連結]({dl_url})")
                dl_html, dl_err = fetch_html(dl_url)
                if dl_err:
                    st.error(dl_err)
                elif dl_html:
                    title, df_cards, raw_text = parse_labs_player_decklist(dl_html)
                    if not df_cards.empty:
                        total = int(df_cards["count"].sum())
                        st.success(f"已載入：**{title}**（共 **{total}** 張）")
                        vl, vr = st.columns([1.45, 1])
                        with vl:
                            with st.spinner("合成卡表拼圖中..."):
                                grid_img = render_deck_grid(df_cards, cols=grid_cols)
                            st.image(grid_img, caption=f"{title}（每列 {grid_cols} 張）", use_container_width=True)
                            buf = io.BytesIO()
                            grid_img.save(buf, format="PNG")
                            st.download_button(
                                "📥 下載拼圖 PNG",
                                data=buf.getvalue(),
                                file_name=f"decklist_{event_code}_{chosen_player['player']}.png",
                                mime="image/png",
                            )
                        with vr:
                            st.markdown("**卡表明細**")
                            st.dataframe(df_cards[["count", "card_name"]], use_container_width=True, height=460)
                            st.text_area("可複製文字", value=raw_text, height=180)
                    else:
                        st.info("無法自動拆出卡表，請直接點上方連結查看")

        st.divider()
        st.subheader("📝 自訂貼上 PTCGL Decklist（計 60 張 + 拼圖）")
        sample = """Pokémon: 19
4 Dreepy TWM 128
4 Drakloak TWM 129
3 Dragapult ex TWM 130
2 Munkidori TWM 95
2 Budew ASC 16
1 Dunsparce TEF 128
1 Dudunsparce TEF 129
1 Meowth ex POR 62
1 Fezandipiti ex ASC 142

Trainer: 32
4 Lillie's Determination MEG 119
3 Boss's Orders MEG 114
2 Crispin SCR 133
1 Rosa's Encouragement POR 84
1 Judge POR 76
4 Buddy-Buddy Poffin TEF 144
4 Poké Pad POR 81
4 Crushing Hammer POR 71
3 Ultra Ball MEG 131
3 Night Stretcher ASC 196
1 Unfair Stamp TWM 165
2 Risky Ruins MEG 127

Energy: 9
3 Fire Energy MEE 10
3 Psychic Energy MEE 13
3 Darkness Energy MEE 15"""
        raw = st.text_area("貼上 Decklist 文字", value=sample, height=220, key="labs_ptcgl")
        grid_df = parse_ptcgl(raw, custom_img_tmpl)
        if not grid_df.empty:
            total = int(grid_df["count"].sum())
            diff = total - 60
            over4 = grid_df[(grid_df["count"] > 4) & (grid_df["section"] != "Energy")]
            m1, m2, m3 = st.columns(3)
            m1.metric("總張數", f"{total} / 60")
            m2.metric("差距", f"{diff:+d}")
            m3.metric("超過 4 張的非能量卡", len(over4))
            if diff != 0:
                st.warning(f"目前 {total} 張（{'多出' if diff > 0 else '還差'} {abs(diff)} 張）")
            if not over4.empty:
                st.warning("超過 4 張：" + ", ".join(over4["card_name"].tolist()))
            with st.expander("🎲 起手 7 張至少抽到 1 張機率（超幾何）"):
                probs = [
                    {
                        "分類": r["section"],
                        "卡名": r["card_name"],
                        "張數": int(r["count"]),
                        "起手7張至少1張 (%)": hypergeom_at_least(
                            max(total, 1), int(r["count"]), min(7, max(total, 1))
                        ),
                    }
                    for _, r in grid_df.iterrows()
                ]
                st.dataframe(pd.DataFrame(probs), use_container_width=True, height=300)
            if st.button("🖼️ 產生自訂卡表拼圖", key="labs_grid_btn"):
                with st.spinner("產生中..."):
                    st.session_state["deck_grid_img"] = render_deck_grid(grid_df, cols=grid_cols)
            if "deck_grid_img" in st.session_state:
                st.image(
                    st.session_state["deck_grid_img"],
                    caption=f"Custom Decklist（每列 {grid_cols} 張）",
                    use_container_width=True,
                )
                buf = io.BytesIO()
                st.session_state["deck_grid_img"].save(buf, format="PNG")
                st.download_button(
                    "📥 下載自訂拼圖",
                    data=buf.getvalue(),
                    file_name=f"custom_decklist_{event_code}.png",
                    mime="image/png",
                )

    # Tab 5 Target
    with tabs[4]:
        st.subheader(f"🎯 目標牌組統計（{event_code}）")
        if df_target.empty:
            st.info("目前沒有 Metagame 資料或關鍵字無符合")
        else:
            c1, c2 = st.columns([1.05, 1.45])
            with c1:
                fig = px.bar(
                    df_target.sort_values("合計人數", ascending=True),
                    x="合計人數",
                    y="目標牌組",
                    orientation="h",
                    text="合計人數",
                    title="目標牌組使用人數",
                )
                fig.update_layout(height=380, margin=dict(l=10, r=10, t=40, b=10))
                st.plotly_chart(fig, use_container_width=True)
            with c2:
                st.dataframe(df_target, use_container_width=True, height=380)
            st.download_button(
                "📥 下載目標牌組統計",
                data=to_excel_bytes({"Target": df_target, "Metagame": df_mg}),
                file_name=f"target_decks_{event_code}.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )

# ---------- 試 Deck 模擬器 ----------
else:
    st.header("🧪 試 Deck 模擬器")

    # 從本機已存卡表載入
    saved_decks = list_saved_files(DATA_DECKS, "*.csv")[:30]
    if saved_decks or st.session_state.get("loaded_deck_csv"):
        with st.expander("📂 從本機已存卡表載入", expanded=bool(st.session_state.get("loaded_deck_csv"))):
            default_idx = 0
            paths = saved_decks
            if st.session_state.get("loaded_deck_csv"):
                p0 = Path(st.session_state["loaded_deck_csv"])
                if p0.exists() and p0 not in paths:
                    paths = [p0] + paths
            if paths:
                labels = [p.name for p in paths]
                di = st.selectbox("選擇卡表 CSV", range(len(labels)), format_func=lambda i: labels[i], key="sim_load_deck")
                if st.button("載入選中的本機卡表"):
                    loaded = load_dataframe(paths[di])
                    if not loaded.empty and "card_name" in loaded.columns and "count" in loaded.columns:
                        st.session_state["sim_df_from_file"] = loaded
                        # 轉成 PTCGL 文字方便編輯
                        lines = []
                        for _, r in loaded.iterrows():
                            lines.append(f"{int(r['count'])} {r['card_name']}")
                        st.session_state["sim_raw_from_file"] = "\n".join(lines)
                        st.success(f"已載入 {paths[di].name}")
                    else:
                        st.warning("此檔格式不符合（需要 count / card_name 欄）")

    sample = """Pokémon: 19
4 Dreepy TWM 128
4 Drakloak TWM 129
3 Dragapult ex TWM 130
2 Munkidori TWM 95
2 Budew ASC 16
1 Dunsparce TEF 128
1 Dudunsparce TEF 129
1 Meowth ex POR 62
1 Fezandipiti ex ASC 142

Trainer: 32
4 Lillie's Determination MEG 119
3 Boss's Orders MEG 114
4 Buddy-Buddy Poffin TEF 144
4 Ultra Ball MEG 131
3 Night Stretcher ASC 196
2 Crispin SCR 133
2 Nest Ball SVI 181
1 Judge POR 76
1 Super Rod PAL 188
1 Switch SVI 194
1 Lost Vacuum LOR 162
1 Escape Rope BST 125
1 Canceling Cologne ASR 136
1 Nest Ball SVI 181

Energy: 9
4 Basic Psychic Energy
3 Basic Darkness Energy
2 Basic Fire Energy"""
    default_raw = st.session_state.pop("sim_raw_from_file", sample)
    raw = st.text_area("貼上 PTCGL 格式 Decklist", value=default_raw, height=260, key="sim_raw")
    if "sim_df_from_file" in st.session_state and not raw.strip():
        df_deck = st.session_state["sim_df_from_file"]
    else:
        df_deck = parse_ptcgl(raw, custom_img_tmpl)
    if df_deck.empty:
        st.warning("請貼上有效的卡表")
        st.stop()

    if auto_save and st.button("💾 儲存目前卡表到本機"):
        p = save_decklist_snapshot("custom_sim", df_deck, "sim", "user")
        st.success(f"已存：{p}")

    total = int(df_deck["count"].sum())
    m1, m2, m3 = st.columns(3)
    m1.metric("總張數", f"{total} / 60")
    m2.metric("Pokémon 種類", len(df_deck[df_deck["section"] == "Pokémon"]))
    m3.metric("Trainer 種類", len(df_deck[df_deck["section"] == "Trainer"]))
    if total != 60:
        st.warning(f"目前 {total} 張，建議調成 60 張再模擬")

    deck_list = build_deck_list(df_deck)

    st.divider()
    st.subheader("① 單卡開手機率（超幾何）")
    prob_rows = []
    for _, r in df_deck.iterrows():
        name = r["card_name"]
        cnt = int(r["count"])
        p7 = hypergeom_at_least(total, cnt, 7)
        p15 = hypergeom_at_least(total, cnt, 15)
        prob_rows.append(
            {
                "卡名": name,
                "張數": cnt,
                "開手7張至少1張(%)": p7,
                "前15張至少1張(%)": p15,
            }
        )
    st.dataframe(pd.DataFrame(prob_rows), use_container_width=True, height=320)

    st.divider()
    st.subheader("② 蒙地卡羅模擬（開手 + Mulligan）")
    n_sim = st.slider("模擬次數", 2000, 15000, 6000, 1000)
    if st.button("開始模擬開手 / Mulligan", type="primary"):
        with st.spinner("模擬中..."):
            result = simulate_opening(deck_list, n_sim=n_sim)
        if "error" in result:
            st.error(result["error"])
        else:
            c1, c2, c3, c4 = st.columns(4)
            c1.metric("平均 Mulligan 次數", result["avg_mulligan"])
            c2.metric("0 次 Mulligan %", f"{result['mulligan_0_pct']}%")
            c3.metric("有 Pokémon 開手 %", f"{result['has_pokemon_pct']}%")
            c4.metric("模擬次數", result["sims"])
            st.json(result)

    st.divider()
    st.subheader("③ 關鍵組合機率（自訂）")
    st.caption("輸入你想同時看到的卡，例如：Dragapult + Ultra Ball + Energy")
    col_a, col_b = st.columns(2)
    with col_a:
        card1 = st.text_input("卡1 關鍵字", value="Dragapult")
        need1 = st.number_input("卡1 至少幾張", 1, 4, 1)
    with col_b:
        card2 = st.text_input("卡2 關鍵字", value="Ultra Ball")
        need2 = st.number_input("卡2 至少幾張", 1, 4, 1)
    card3 = st.text_input("卡3 關鍵字（選填）", value="")
    need3 = st.number_input("卡3 至少幾張", 0, 4, 0)
    if st.button("計算組合機率"):
        req = {}
        if card1.strip():
            req[card1.strip()] = need1
        if card2.strip():
            req[card2.strip()] = need2
        if card3.strip() and need3 > 0:
            req[card3.strip()] = need3
        if not req:
            st.warning("請至少輸入一張卡")
        else:
            with st.spinner("計算中..."):
                pct = combo_prob(deck_list, req, draws=7, n_sim=8000)
            st.success(f"開手同時滿足條件的機率約 **{pct}%**")
            st.write("條件：", req)

    st.divider()
    st.subheader("④ Prize 卡機率")
    prize_card = st.text_input("想知道哪張卡進 Prize 的機率", value="Boss's Orders")
    if st.button("計算 Prize 機率"):
        with st.spinner("計算中..."):
            p = prize_prob(deck_list, prize_card, prizes=6, n_sim=6000)
        st.info(f"「{prize_card}」至少 1 張進 Prize 的機率約 **{p}%**")

    st.divider()
    st.subheader("⑤ 卡表拼圖")
    if st.button("產生拼圖"):
        with st.spinner("產生中..."):
            img = render_deck_grid(df_deck, cols=grid_cols)
            st.session_state["sim_grid"] = img
    if "sim_grid" in st.session_state:
        st.image(st.session_state["sim_grid"], use_container_width=True)
        buf = io.BytesIO()
        st.session_state["sim_grid"].save(buf, format="PNG")
        st.download_button(
            "下載拼圖 PNG",
            data=buf.getvalue(),
            file_name="deck_sim_grid.png",
            mime="image/png",
        )

st.markdown("---")
st.caption(
    "資料來源：limitlesstcg.com / labs.limitlesstcg.com ｜ "
    "模擬僅供參考，實際對局仍有運氣與操作因素"
)
