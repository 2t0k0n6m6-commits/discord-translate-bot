"""Discord 外国語投稿の自動翻訳（GitHub Actions 用）

各チャンネルの最新投稿を読み、日本語以外の投稿を Gemini でまとめて翻訳し、
元の投稿への返信として投稿する。

処理済みかどうかは「ボットがすでに返信しているか」で判定するため、
状態ファイルは持たない。

環境変数
  DISCORD_BOT_TOKEN : ボットのトークン（必須）
  GEMINI_API_KEY    : Gemini の API キー（必須）
  DRY_RUN           : true なら投稿せず、訳文をログに出すだけ
  GEMINI_MODEL      : モデル名（省略時は gemini-flash-lite-latest）
  WINDOW_MINUTES    : この分数より新しい投稿だけを対象にする（省略時 30）
"""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

CHANNEL_IDS = {
    # 英語
    "1395237960646918224": "英語",
    "1511782772795248821": "英語2",
    "1511782947009859584": "英語3",
    "1512455849547927612": "英語4",
    "1513228603028934766": "英語5",
    "1513698183417692351": "英語6",
    "1499101544505802792": "英語速報",
    "1511820068265267200": "米レポート",
    "1279611428508274771": "米国株",
    "1507391206110527509": "米国株2",
    "1511788136118878359": "米国株ニュース",
    "1511795902262808747": "本文",
    # 半導体
    "1283398848286425100": "半導体",
    "1507396032626167938": "半導体3",
    "1516854763415932979": "半導体4",
    # 韓国語・中国語
    "1511801153984266271": "韓国人",
    "1533486343185764352": "韓国人2",
    "1534248725143224360": "韓国人3",
    "1516834417815982140": "台湾人",
    "1534317089328857129": "台湾ニュース",
    "1516846340863164546": "中国人",
}

# チャンネル名からIDを自動解決して監視対象に追加するチャンネル
CHANNEL_NAMES = [
    "🤪外国人あおり",
    "┣-ai",
    "ai公式",
]

TEXT_CHANNEL_TYPES = {0, 5}  # 0: GUILD_TEXT, 5: GUILD_ANNOUNCEMENT

MAX_PER_RUN = 80          # 1回の実行で翻訳する最大件数
BATCH_SIZE = 10           # Gemini 1回あたりにまとめる件数
MIN_LEN_LATIN = 25        # 短い投稿を飛ばす文字数（英語など）
MIN_LEN_CJK = 12          # 同（漢字・ハングルを含む投稿）
SUMMARY_MIN_LEN_LATIN = 260  # この文字数以上の長文（英語など）のみ1行要約を付与
SUMMARY_MIN_LEN_CJK = 130    # 同（漢字・ハングルを含む投稿）
EMBED_COLOR = 0x2B7DE9    # Embed 左帯カラー（落ち着いたブルー）
EMBED_DESC_LIMIT = 3800   # Discord Embed description 上限(4096)に対する安全上限
DEDUP_SIMILARITY = 0.8    # この割合以上似ている投稿は重複とみなす
DISCORD = "https://discord.com/api/v10"
DISCORD_EPOCH = 1420070400000
UA = "DiscordBot (https://github.com, 1.0)"

TOKEN = os.environ.get("DISCORD_BOT_TOKEN", "")
GKEY = os.environ.get("GEMINI_API_KEY", "")
DRY = os.environ.get("DRY_RUN", "true").lower() == "true"
MODELS = [os.environ.get("GEMINI_MODEL") or "gemini-flash-lite-latest", "gemini-flash-latest"]
WINDOW_MIN = int(os.environ.get("WINDOW_MINUTES") or 30)


def http(method, url, headers=None, body=None):
    data = json.dumps(body).encode() if body is not None else None
    h = {"User-Agent": UA, **(headers or {})}
    if data is not None:
        h["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=h, method=method)
    for attempt in range(5):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.status, json.loads(r.read().decode() or "null")
        except urllib.error.HTTPError as e:
            text = e.read().decode(errors="replace")
            if e.code == 429 and attempt < 4:  # 回数制限なら待って再試行
                try:
                    wait = float(json.loads(text).get("retry_after"))
                except Exception:
                    try:
                        wait = float(e.headers.get("Retry-After"))
                    except Exception:
                        wait = 0
                if wait <= 0:
                    # Cloudflare の 1015 などは Discord のみ間隔を広げながら待つ
                    wait = 5 * (2 ** attempt) if url.startswith(DISCORD) else 2
                time.sleep(min(wait, 60) + 0.5)
                continue
            if e.code in (500, 502, 503, 504) and attempt < 2:  # 混雑なら少し待って再試行
                time.sleep(5 * (attempt + 1))
                continue
            return e.code, text[:300]
        except Exception as e:  # 通信エラー
            if attempt < 2:
                time.sleep(2)
                continue
            return 0, str(e)[:300]


def discord(method, path, body=None):
    return http(method, DISCORD + path, {"Authorization": "Bot " + TOKEN}, body)


def snowflake_ms(sid):
    return (int(sid) >> 22) + DISCORD_EPOCH


def extract_text(m):
    parts = []
    if m.get("content"):
        parts.append(m["content"])
    for e in m.get("embeds") or []:
        d = e.get("description")
        if d and d not in parts:
            parts.append(d)
    s = "\n".join(parts)
    s = re.sub(r"\[[^\]]*\]\(<?https?://[^)\s]*>?\)", " ", s)  # [Tweeted](URL) などのリンク
    s = re.sub(r"https?://\S+", " ", s)
    s = re.sub(r"<a?:\w+:\d+>", " ", s)
    s = re.sub(r"<@[!&]?\d+>|<#\d+>", " ", s)
    s = re.sub(r"\\([\\_*.~`|>\-\[\]()#+!])", r"\1", s)  # Markdown のエスケープ記号を外す
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


def is_japanese(s):
    return re.search(r"[\u3040-\u309F\u30A0-\u30FF]", s) is not None


def too_short(s):
    cjk = re.search(r"[\u4E00-\u9FFF\uAC00-\uD7AF]", s) is not None
    return len(s) < (MIN_LEN_CJK if cjk else MIN_LEN_LATIN)


def needs_summary(s):
    """長文投稿のみ1行要約の対象にする（短文のトークン消費を抑える）。"""
    cjk = re.search(r"[\u4E00-\u9FFF\uAC00-\uD7AF]", s) is not None
    return len(s) >= (SUMMARY_MIN_LEN_CJK if cjk else SUMMARY_MIN_LEN_LATIN)


def normalize(s):
    s = re.sub(r"\s+", " ", s.lower())
    return re.sub(r"[^\w\u00C0-\uFFFF ]", "", s).strip()[:60]


def similarity(a, b):
    A = {a[i:i + 2] for i in range(len(a) - 1)}
    B = {b[i:i + 2] for i in range(len(b) - 1)}
    u = len(A | B)
    return len(A & B) / u if u else 0.0


def split_message(text, limit=EMBED_DESC_LIMIT):
    """Discord の文字数上限に収まるよう、段落や文の区切りで分割する。"""
    chunks = []
    while len(text) > limit:
        cut = max(text.rfind("\n", 0, limit), text.rfind("。", 0, limit) + 1)
        if cut <= 0:
            cut = limit
        chunks.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    if text:
        chunks.append(text)
    return chunks


def clean_formatted_text(text):
    """訳文の余分な空行・空白を整える。"""
    s = str(text or "").replace("\r\n", "\n").strip()
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s


def build_embed_payloads(ja, summary="", ch_name="", reply_to_id=None):
    """翻訳結果を PC・スマホ両対応の Discord Embed 返信ペイロードへ整形する。"""
    body_text = clean_formatted_text(ja)
    summary_text = clean_formatted_text(summary).replace("\n", " ").strip()
    if summary_text:
        full_text = f"> 📌 **要点**：{summary_text}\n\n{body_text}"
    else:
        full_text = body_text

    chunks = split_message(full_text, limit=EMBED_DESC_LIMIT)
    total = len(chunks)
    payloads = []
    for k, chunk in enumerate(chunks):
        footer_parts = ["🌐 自動翻訳"]
        if ch_name:
            footer_parts.append(ch_name)
        footer_text = "｜".join(footer_parts)
        if total > 1:
            footer_text += f" ({k + 1}/{total})"

        embed = {
            "description": chunk,
            "color": EMBED_COLOR,
            "footer": {"text": footer_text},
        }
        body = {
            "embeds": [embed],
            "allowed_mentions": {"parse": []},
        }
        if k == 0 and reply_to_id:  # 最初の1通だけ、元の投稿への返信にする
            body["message_reference"] = {
                "message_id": reply_to_id,
                "fail_if_not_exists": False,
            }
        payloads.append(body)
    return payloads


def translate(batch):
    items = [
        {
            "i": i,
            "long": needs_summary(it["text"]),
            "text": it["text"][:4000],
        }
        for i, it in enumerate(batch)
    ]
    prompt = (
        "次の投稿を自然で読みやすい日本語に翻訳・整形してください。\n"
        "- ティッカー（$NVDA など）、会社名、数値、単位、ハッシュタグ、@ユーザー名はそのまま残す。\n"
        "- 重要な数値（売上・利益・増減率・価格・目標株価など）や結論の要点だけを **太字** にする（過剰にしない）。\n"
        "- 複数の話題や項目がある投稿は、適切に段落分け（空行）や箇条書き（・）を使ってスマホでも読みやすくする。Markdown の表（|）は使わない。\n"
        "- long が true の項目のみ、summary に 40〜60 文字程度の簡潔な1行要約を入れる。long が false の項目は summary を空文字にする。\n"
        "- すでに日本語の場合、または翻訳する意味がない場合は ja と summary を空文字にする。\n"
        '- 説明や前置きは書かず、次の形式の JSON 配列だけを返す: [{"i":0,"summary":"...","ja":"..."}]\n\n'
        + json.dumps(items, ensure_ascii=False)
    )
    for model in MODELS:  # 混雑などで失敗したら別のモデルで再試行
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        code, res = http("POST", url, {"x-goog-api-key": GKEY}, {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.2, "responseMimeType": "application/json"},
        })
        if code == 200:
            break
        print(f"Gemini エラー {model} {code} {str(res)[:150]}")
    if code != 200:
        return None
    try:
        arr = json.loads(res["candidates"][0]["content"]["parts"][0]["text"])
    except Exception as e:
        print(f"Gemini 解析エラー {e}")
        return None
    out = [{"ja": "", "summary": ""} for _ in batch]
    for o in arr:
        i = o.get("i") if isinstance(o, dict) else None
        if isinstance(i, int) and 0 <= i < len(out):
            ja = str(o.get("ja") or "").strip()
            summary = str(o.get("summary") or "").strip() if items[i]["long"] else ""
            out[i] = {"ja": ja, "summary": summary}
    return out


def resolve_channels(base_channels, target_names, discord_fn=discord):
    """CHANNEL_IDS に加え、CHANNEL_NAMES に一致するチャンネルを Discord API から自動取得して統合する。"""
    channels = dict(base_channels)
    targets = {name.strip().lower(): name.strip() for name in target_names if name and name.strip()}
    if not targets:
        return channels

    code, guilds = discord_fn("GET", "/users/@me/guilds")
    if code != 200 or not isinstance(guilds, list):
        print(f"サーバー一覧の取得失敗（名前指定チャンネルはスキップ）: {code}")
        return channels

    matched_keys = set()
    for guild in guilds:
        gid = guild.get("id")
        if not gid:
            continue
        time.sleep(0.25)
        c_code, g_channels = discord_fn("GET", f"/guilds/{gid}/channels")
        if c_code != 200 or not isinstance(g_channels, list):
            print(f"チャンネル一覧の取得失敗 guild={gid} code={c_code}")
            continue
        for ch in g_channels:
            if ch.get("type") not in TEXT_CHANNEL_TYPES:
                continue
            ch_id = str(ch.get("id") or "")
            ch_name = str(ch.get("name") or "").strip()
            key = ch_name.lower()
            if ch_id and key in targets:
                matched_keys.add(key)
                if ch_id not in channels:
                    channels[ch_id] = targets[key]

    for key, orig_name in targets.items():
        if key not in matched_keys:
            print(f"チャンネル未検出: {orig_name}")
    return channels


def main():
    if not TOKEN or not GKEY:
        sys.exit("DISCORD_BOT_TOKEN と GEMINI_API_KEY を設定してください")
    code, me = discord("GET", "/users/@me")
    if code == 429:
        print(f"Discord の一時的な回数制限のため、今回は見送ります（次回に取得）: {me}")
        return
    if code != 200:
        sys.exit(f"ボットの情報を取得できません: {code} {me}")
    bot_id = me["id"]
    now_ms = time.time() * 1000
    cutoff = now_ms - WINDOW_MIN * 60 * 1000

    channels = resolve_channels(CHANNEL_IDS, CHANNEL_NAMES)
    queue, seen = [], []
    for ch, name in channels.items():
        code, msgs = discord("GET", f"/channels/{ch}/messages?limit=50")
        time.sleep(0.25)
        if code != 200:
            print(f"取得失敗 {name} {code} {msgs}")
            continue
        replied = {
            (m.get("message_reference") or {}).get("message_id")
            for m in msgs if m["author"]["id"] == bot_id
        }
        count = 0
        for m in sorted(msgs, key=lambda x: int(x["id"])):
            if m["author"]["id"] == bot_id or m["id"] in replied:
                continue
            if snowflake_ms(m["id"]) < cutoff:
                continue
            text = extract_text(m)
            if not text or is_japanese(text) or too_short(text):
                continue
            norm = normalize(text)
            if any(similarity(norm, s) >= DEDUP_SIMILARITY for s in seen):
                continue
            seen.append(norm)
            queue.append({"ch": ch, "name": name, "id": m["id"], "text": text})
            count += 1
        print(f"{name}: 新しい投稿 {len(msgs)}件中 翻訳対象 {count}件")

    queue = queue[:MAX_PER_RUN]
    done = 0
    for i in range(0, len(queue), BATCH_SIZE):
        batch = queue[i:i + BATCH_SIZE]
        out = translate(batch)
        if out is None:
            continue
        for it, res_item in zip(batch, out):
            ja = res_item["ja"]
            summary = res_item["summary"]
            if not ja:
                continue
            if not is_japanese(ja):  # 訳されずに原文のまま返ってきたものは出さない
                print(f"未翻訳のため除外 {it['name']} {it['id']}")
                continue
            done += 1
            if DRY:
                sum_line = f"\n要点: {summary}" if summary else ""
                print(f"\n[試運転] {it['name']} {it['id']}\n原文: {it['text'][:150]}{sum_line}\n訳文: {ja}")
                continue
            payloads = build_embed_payloads(
                ja=ja,
                summary=summary,
                ch_name=it["name"],
                reply_to_id=it["id"],
            )
            for body in payloads:
                code, res = discord("POST", f"/channels/{it['ch']}/messages", body)
                if code >= 300:
                    print(f"投稿失敗 {it['name']} {code} {res}")
                    break
                time.sleep(0.5)
    print(f"\n完了: 翻訳 {done}件（{'試運転' if DRY else '投稿済み'}）")


if __name__ == "__main__":
    main()
