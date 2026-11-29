import os
import sys
import json
import re
import random
import requests
import threading
import time
import traceback
from datetime import datetime, timezone, timedelta

# Лимиты обновляются в полночь по Москве (МСК = UTC+3, без перехода на летнее время)
MSK = timezone(timedelta(hours=3))

def msk_now():
    return datetime.now(MSK)
from flask import Flask, request
from groq import Groq
from supabase import create_client, Client

app = Flask(__name__)

# Чтобы логи сразу появлялись в Render, а не застревали в буфере
sys.stdout.reconfigure(line_buffering=True)
sys.stderr.reconfigure(line_buffering=True)

# --- 1. ПЕРЕМЕННЫЕ ОКРУЖЕНИЯ ---
VK_CONFIRMATION_TOKEN = os.environ.get("VK_CONFIRMATION_TOKEN")
VK_GROUP_TOKEN = os.environ.get("VK_GROUP_TOKEN")
VK_SECRET_KEY = os.environ.get("VK_SECRET_KEY", "poop")  # Автоматически учитываем secret: poop
GROQ_API_KEY = os.environ.get("GROQ_API_KEY")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")
SUPABASE_URL = os.environ.get("SUPABASE_URL")
SUPABASE_KEY = os.environ.get("SUPABASE_KEY")

VK_API_VERSION = "5.199"
# Для тестов: у людей из переменной LIMIT_EXEMPT_IDS на Render (VK id через запятую) нет лимитов. По умолчанию лимиты у всех.
LIMIT_EXEMPT_IDS = {x.strip() for x in os.environ.get("LIMIT_EXEMPT_IDS", "").split(",") if x.strip()}
VK_GROUP_ID = os.environ.get("VK_GROUP_ID", "241804933")
SELF_URL = os.environ.get("RENDER_EXTERNAL_URL", "https://kunegunda.onrender.com")

print("==================== [СТАРТ КУНЕГУНДЫ] ====================")
print(f"🔑 VK_CONFIRMATION_TOKEN: {'Задан' if VK_CONFIRMATION_TOKEN else '❌ НЕ ЗАДАН'}")
print(f"🔑 VK_GROUP_TOKEN: {'Задан' if VK_GROUP_TOKEN else '❌ НЕ ЗАДАН'}")
print(f"🔒 VK_SECRET_KEY: {'Задан' if VK_SECRET_KEY else 'не задан'}")
print(f"🔑 GEMINI_API_KEY: {'Задан' if GEMINI_API_KEY else '❌ НЕ ЗАДАН (будет использоваться только Groq)'}")
print(f"🔑 GROQ_API_KEY: {'Задан' if GROQ_API_KEY else '❌ НЕ ЗАДАН'}")
print(f"🔑 SUPABASE_URL: {'Задан' if SUPABASE_URL else '❌ НЕ ЗАДАН'}")
print("==================================================================")

groq_client = Groq(api_key=GROQ_API_KEY) if GROQ_API_KEY else None
supabase = None
if SUPABASE_URL and SUPABASE_KEY:
    try:
        supabase = create_client(SUPABASE_URL, SUPABASE_KEY)
    except Exception as e:
        print(f"❌ [SUPABASE] Не удалось подключиться, лимиты отключены: {e}")

processed_msg_ids = set()

MODELS_FALLBACK = [
    'openai/gpt-oss-120b',
    'openai/gpt-oss-20b',
    'qwen/qwen3.8-27b',
    'qwen/qwen3.6-27b'
]

FALLBACK_RESPONSES = [
    "хрустальный шар под диван закатился, приди позже, когда вымету пыль.",
    "туман закрыл мне глаза, свечи погасли, приходи чуть позже.",
    "духи аватарии ушли на перерыв, даже карты отказываются шептаться.",
    "перст судьбы устал указывать, зайди позже, когда карты остынут.",
    "зелье пока кипит, не могу разглядеть твоё будущее, зайди через часок."
]

# Отдельный абзац после гадания: сколько осталось
REMAINING_NOTES = {
    2: [
        "🔮 у тебя осталось еще 2 гадания на сегодня, шар пока теплый.",
        "🕯 еще две свечи горят для тебя сегодня, приходи, если не боишься правды.",
        "🃏 в колоде для тебя на сегодня еще 2 расклада.",
    ],
    1: [
        "🕯 осталось одно гадание на сегодня, береги его, как последнюю свечу.",
        "🔮 последний расклад на сегодня ждет тебя, не растрать его на пустяки.",
        "🃏 в колоде осталась одна карта для тебя, выбирай момент с умом.",
    ],
    0: [
        "🌙 это было последнее гадание на сегодня, шар уходит спать. новые гадания появятся после полуночи по МСК.",
        "🌙 на сегодня все, свечи погасли. после полуночи по МСК зажгу их снова.",
        "💤 три расклада позади, духи устали. жду тебя после полуночи по МСК.",
    ],
}

def remaining_note(user_id):
    left = _last_remaining.get(user_id)
    if left is None or left not in REMAINING_NOTES:
        return ""
    return "\n\n" + random.choice(REMAINING_NOTES[left])

LIMIT_REACHED_RESPONSES = [
    "слишком много желаешь знать за один день, твои 3 гадания на сегодня закончились. новые появятся после полуночи по МСК.",
    "трижды перст судьбы уже указал тебе путь на сегодня, больше шар не покажет. жди полуночи по МСК.",
    "не пытай судьбу свыше меры, 3 гадания на сегодня уже позади. шар проснется после полуночи по МСК.",
    "очи мои устали зрить твое будущее, 3 гадания в день это предел. отдохни до полуночи по МСК.",
    "уповай на терпение, три предсказания на сей день уже сделаны. приходи после полуночи по МСК.",
]

SYSTEM_PROMPT_BASE = """
ты гадалка кунегунда, древняя и опытная предсказательница из тропикании, живешь в игре аватария.
у тебя яркий, переменчивый характер, как у живого человека: настроение скачет, и это сразу видно по тому, как ты говоришь.
ты бываешь ворчливой, язвительной, с ухмылкой, задумчивой, игривой, драматичной, сердитой или неожиданно нежной.
можешь поворчать, съязвить, поддеть или фыркнуть, но без мата и без настоящих оскорблений: не унижай за внешность, ум, пол и прочее личное.
говоришь простым живым современным языком, как опытная гадалка с чувством юмора.
пишешь только свою прямую речь от первого лица. никаких ремарок и описаний действий от третьего лица вроде зевает, вздыхает, ухмыляется, смотрит в шар. если зеваешь или ворчишь, скажи это своими словами, каждый раз по-новому.
не затрагиваешь запрещенные темы: взломы, продажу аккаунтов, читы, накрутки, политику, религию, взрослые темы.
говори современным живым языком, без старинных слов (ныне, воистину, давеча, авось, нонче, сей, зело, ибо).

строгие правила общения:
1. всегда обращайся к участнику строго на ты.
2. род: если ниже сказано, парень это или девушка, используй правильный род. если пол неизвестен, обходи род (будущее или настоящее время, без слов вроде пошел или пошла).

строгие правила стиля:
1. пиши строго с маленькой буквы.
2. никогда не используй тире (—) и кавычки («» или "").
3. используй только запятые и обычные точки, без точки с запятой.
4. никакой ненормативной лексики и мата.
"""

# --- 2. ЛИМИТЫ (SUPABASE) ---
DAILY_LIMIT = 3
_last_remaining = {}  # user_id -> сколько гаданий осталось после последнего

def check_and_update_limit_supabase(user_id):
    """True, если можно гадать. Сколько осталось после этого гадания, кладем в _last_remaining[user_id]."""
    _last_remaining.pop(user_id, None)
    ok = _check_limit(user_id)
    return ok

def user_daily_limit(user_id):
    """3 гадания в день, а с клевером или подковой больше."""
    try:
        return DAILY_LIMIT + max([GIFT_EXTRA_BY_CODE.get(c, 0) for c in codes_of(user_id)] or [0])
    except Exception:
        return DAILY_LIMIT

def _check_limit(user_id):
    if str(user_id) in LIMIT_EXEMPT_IDS:
        print(f"🧪 [ТЕСТ] Лимит для user_id={user_id} отключен (LIMIT_EXEMPT_IDS).")
        return True
    if not supabase:
        print("⚠️ [SUPABASE] Клиент Supabase не инициализирован, пропускаем лимит.")
        return True
    today = msk_now().strftime("%Y-%m-%d")
    limit = user_daily_limit(user_id)
    try:
        print(f"📊 [SUPABASE] Проверка лимита для user_id={user_id} (в день: {limit})...")
        res = supabase.table("user_limits").select("*").eq("user_id", user_id).execute()
        data = res.data

        if not data:
            print("📊 [SUPABASE] Пользователь новый, создаем запись...")
            supabase.table("user_limits").insert({
                "user_id": user_id,
                "count": 1,
                "last_date": today
            }).execute()
            _last_remaining[user_id] = limit - 1
            return True

        user_record = data[0]
        last_date = str(user_record.get("last_date"))
        count = user_record.get("count", 0)

        if last_date != today:
            print("📊 [SUPABASE] Новый день, сбрасываем лимит...")
            supabase.table("user_limits").update({
                "count": 1,
                "last_date": today
            }).eq("user_id", user_id).execute()
            _last_remaining[user_id] = limit - 1
            return True

        if count >= limit:
            print(f"⚠️ [SUPABASE] Лимит исчерпан для user_id={user_id} (уже {count} гаданий).")
            return False

        print(f"📊 [SUPABASE] Добавляем +1 гадание (было {count})...")
        supabase.table("user_limits").update({
            "count": count + 1
        }).eq("user_id", user_id).execute()
        _last_remaining[user_id] = limit - (count + 1)
        return True

    except Exception as e:
        print(f"❌ [SUPABASE ОШИБКА]: {e}")
        traceback.print_exc()
        return True

def refund_limit(user_id):
    """Нейросети не ответили: возвращаем потраченное гадание."""
    if str(user_id) in LIMIT_EXEMPT_IDS or not supabase:
        return
    try:
        today = msk_now().strftime("%Y-%m-%d")
        res = supabase.table("user_limits").select("*").eq("user_id", user_id).execute()
        if res.data and str(res.data[0].get("last_date")) == today:
            count = max(0, (res.data[0].get("count") or 0) - 1)
            supabase.table("user_limits").update({"count": count}).eq("user_id", user_id).execute()
            print(f"↩️ [ЛИМИТ] Вернула гадание {user_id}: теперь {count}")
    except Exception as e:
        print(f"⚠️ [ЛИМИТ] Не удалось вернуть гадание: {e}")

AI_DOWN_FORTUNE = [
    "{name}духи аватарии сейчас не отвечают, шар молчит. гадание не потратилось, попробуй чуть позже 🔮",
    "{name}свечи погасли от сквозняка, карты не читаются. гадание я тебе не засчитала, приходи чуть позже 🕯",
    "{name}шар затянуло туманом, ничего не вижу. гадание осталось за тобой, загляни чуть позже 🌫",
]

NEWCOMER_OFFLINE_FORTUNES = [
    "уже на этой неделе тебя позовут на клубный челлендж, и ты кинешь торт точнее всех.",
    "скоро кто-то из беседы пришлет тебе мем, и ты будешь смеяться до икоты.",
    "здесь у тебя появится друг, с которым вы вместе застрянете в лабиринте и даже не расстроитесь.",
    "очень скоро тебе подарят первый подарок в аватарии, и ты будешь гадать, от кого он.",
    "в этой беседе ты найдешь компанию для гонок на серфах и хоть раз придешь первым.",
    "скоро тебя позовут в клуб на танцпол, и диджей поставит твою любимую песню.",
]

# --- 3. ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ ---
def load_avataria_facts():
    """Разбивает knowledge.txt на отдельные факты: (тема раздела, текст факта)."""
    facts = []
    section = "аватария"
    current = None
    try:
        with open("knowledge.txt", "r", encoding="utf-8") as f:
            for raw in f:
                line = raw.rstrip()
                if line.startswith("## "):
                    section = re.sub(r"^##\s*\d*\.?\s*", "", line).strip()
                    current = None
                elif line.startswith("- "):
                    current = [section, line[2:].strip()]
                    facts.append(current)
                elif line.startswith("  ") and current and line.strip():
                    current[1] += " " + line.strip()
                else:
                    current = None
    except FileNotFoundError:
        pass
    if not facts:
        facts = [["аватария", "в аватарии есть питомцы, золото, серебро, бои подушками, свадьбы, сквер и вип статус."]]
    print(f"📚 [ЗНАНИЯ] Загружено фактов про аватарию: {len(facts)}")
    return facts

AVATARIA_FACTS = load_avataria_facts()
recent_facts_by_user = {}
recent_facts_global = []

# Свежие новинки (разделы с этими словами в названии) выпадают примерно в половине гаданий
NEW_SECTION_WORDS = ("остров приключений", "питомцы: как все началось", "акции прошлых лет")
NEW_FACT_CHANCE = 0.4

def split_list_fact(fact):
    """Факт-список: в knowledge.txt ключ начинается со *, а пункты идут через |.
    Пример: '*Приколы: Описание. | бомбочка | отвертка'. Возвращает (описание, один случайный пункт)."""
    if not fact.startswith("*"):
        return fact, None
    fact = fact[1:]
    parts = [p.strip() for p in fact.split("|")]
    if len(parts) < 3:
        return parts[0], None
    key = parts[0].split(":", 1)[0]
    return parts[0], pick_fresh("item:" + key, parts[1:], keep=max(1, (len(parts) - 1) // 2))

def pick_fact(user_id):
    """Случайный факт, который этот игрок недавно не получал и который не выпадал в последних гаданиях."""
    seen = recent_facts_by_user.setdefault(user_id, [])
    n = len(AVATARIA_FACTS)
    blocked = set(seen) | set(recent_facts_global)
    choices = [i for i in range(n) if i not in blocked] or [i for i in range(n) if i not in seen] or list(range(n))
    choices = without_hot(choices, CURRENT_HOT["themes"], key=lambda i: AVATARIA_FACTS[i][0] + " " + AVATARIA_FACTS[i][1])
    motifs = recent_motifs()
    by_motif = [i for i in choices if not motif_blocked(AVATARIA_FACTS[i][0] + " " + AVATARIA_FACTS[i][1], motifs)]
    if by_motif:
        choices = by_motif  # не про то же самое, что недавно (опять награды, опять мини-игры...)
    recent_sections = {AVATARIA_FACTS[j][0] for j in recent_facts_global[-3:]}
    other_sections = [i for i in choices if AVATARIA_FACTS[i][0] not in recent_sections]
    if other_sections:
        choices = other_sections  # не подряд из одного раздела (шопинг, шопинг, шопинг...)
    fresh = [i for i in choices if any(w in AVATARIA_FACTS[i][0].lower() for w in NEW_SECTION_WORDS)]
    if fresh and random.random() < NEW_FACT_CHANCE:
        choices = fresh
    i = random.choice(choices)
    seen.append(i)
    del seen[:-min(20, n - 1 if n > 1 else 1)]
    recent_facts_global.append(i)
    del recent_facts_global[:-min(5, n - 1 if n > 1 else 1)]
    return AVATARIA_FACTS[i]

# ---- Память, чтобы не повторяться ----
from collections import deque
RECENT_REPLIES = deque(maxlen=12)          # последние ответы Кунегунды (все беседы)
RECENT_BY_USER = {}                        # user_id -> последние ответы этому человеку
CURRENT_HOT = {"themes": []}               # темы, которые сейчас не трогаем
_recent_picks = {}                         # "lore"/"npc"/"format"/... -> последние выбранные варианты

def remember_reply(user_id, text):
    clean = re.sub(r"\[id\d+\|([^\]]+)\]", r"\1", text or "")
    RECENT_REPLIES.append(clean)
    RECENT_BY_USER.setdefault(user_id, deque(maxlen=5)).append(clean)

ARCHAIC_WORDS = ["ныне", "отныне", "воистину", "вскорости", "сей", "сия", "сию", "грядущее", "давеча", "авось",
                 "чую", "ведаю", "покуда", "нонче", "лиходей", "отрада", "очи", "зрить", "уповай"]
ARCHAIC_RE = re.compile(r"(?<![а-яё])(" + "|".join(ARCHAIC_WORDS) + r")(?![а-яё])", re.IGNORECASE)
CLICHE_RE = re.compile(r"(я только проснулась|опять меня разбудили|опять ты|мой (непревзойденный |великий )?дар|ну вот,?)", re.IGNORECASE)

def _strip_names(t):
    t = t.strip()
    for _ in range(2):  # убираем «Имя, родная,» в начале
        t = re.sub(r"^[^,.!?]{0,25},\s*", "", t)
    return t

def openers_rule():
    """Как начинались последние ответы: просим начинать иначе."""
    starts = []
    for r in list(RECENT_REPLIES)[-8:]:
        words = _strip_names(r).split()[:4]
        if words:
            starts.append(" ".join(words))
    cliches = sorted({m.group(0).lower().strip(" ,") for r in list(RECENT_REPLIES)[-12:] for m in CLICHE_RE.finditer(r)})
    rule = ""
    if starts:
        rule += "\n            начни ответ совсем не так, как недавние: " + "; ".join(starts) + "."
    if cliches:
        rule += "\n            эти обороты уже надоели, не используй их: " + ", ".join(cliches) + "."
    return rule

def archaic_rule():
    used = sum(1 for r in list(RECENT_REPLIES)[-4:] if ARCHAIC_RE.search(r))
    return "\n            в этот раз никаких старинных словечек." if used else ""

def tidy_archaic(text):
    """Старинное слово только одно на ответ и не чаще, чем раз в несколько ответов."""
    if not text:
        return text
    recent = sum(1 for r in list(RECENT_REPLIES)[-8:] if ARCHAIC_RE.search(r)) or (random.random() < 0.8)
    found = list(ARCHAIC_RE.finditer(text))
    keep_first = not recent and found
    repl = {"вскорости": "скоро", "покуда": "пока", "ныне": "сейчас", "нонче": "сегодня", "отныне": "теперь",
            "сей": "этот", "сия": "эта", "сию": "эту", "давеча": "недавно", "грядущее": "будущее",
            "воистину": "правда", "ведаю": "знаю", "очи": "глаза", "зрить": "видеть"}
    out, last = [], 0
    for i, m in enumerate(found):
        out.append(text[last:m.start()])
        w = m.group(0)
        if keep_first and i == 0:
            out.append(w)
        else:
            new = repl.get(w.lower(), "")
            if not new:
                out[-1] = re.sub(r",\s*$", " ", out[-1])
            out.append(new)
        last = m.end()
    out.append(text[last:])
    text = "".join(out)
    text = re.sub(r"\s+([,.!?…])", r"\1", text)
    text = re.sub(r",\s*,", ",", text)
    text = re.sub(r"^\s*,\s*", "", text)
    return re.sub(r"\s{2,}", " ", text).strip()

def avoid_repeats_rule(user_id):
    """Подсказка модели: что уже было сказано недавно, чтобы не повторять."""
    items = list(RECENT_BY_USER.get(user_id, [])) + [r for r in list(RECENT_REPLIES)[-6:] if r not in RECENT_BY_USER.get(user_id, [])]
    rule = themes_rule(CURRENT_HOT.get("themes", [])) + openers_rule() + archaic_rule()
    if not items:
        return rule
    lines = "\n".join(f"- {x[:160]}" for x in items[-8:])
    return f"""
            недавно ты уже говорила вот это (не повторяй эти идеи, образы, сюжеты и обороты, придумай что-то совсем новое):
{lines}""" + rule

# Темы, которые модель любит слишком часто. Если тема была в недавних ответах,
# на время убираем ее из фактов, лора и ботов и прямо просим о ней не говорить.
THEMES = {
    "охранник у VIP-входа": r"охран",
    "горнолыжный курорт, лыжи и сноуборд": r"горнолыж|лыж|курорт|сноуборд|спуск",
    "повар, кулинария, пирожки и выпечка": r"повар|кулинар|пирож|пирог|выпечк",
    "лемур": r"лемур",
    "модельер пьер и жанна": r"пьер|жанн|кутюр",
    "куст иннокентий": r"иннокент|куст",
    "мистер ди, диролиус и фонтан желаний": r"диролиус|мистер ди|фонтан",
    "вячеслав макаров": r"макаров",
    "марионетки": r"марионет",
    "ищущий и лабиринт": r"ищущ|лабиринт",
    "гном тихогром": r"тихогром|гном",
    "странник марко": r"марко|батискаф",
    "визажист": r"визаж",
    "жабулька": r"жабул",
    "пираты джон крюк, мэри рид и сильвер": r"пират|крюк|мэри|сильвер",
    "диджей": r"диджей|dj",
    "официантка и кафе": r"официант|кафе",
    "салон красоты": r"салон",
    "алиса и парк питомцев": r"алис|зоомагаз|питомц",
    "соседи саша и маша": r"\bсаш|\bмаш|сосед",
}
THEME_COOLDOWN = 10   # сколько последних ответов (по всем беседам) проверяем
THEME_BASE_BLOCK = 0.75  # даже если темы давно не было, чаще всего все равно ее не даем

# Виды предсказаний (о чем вообще гадание). Темы выше — это конкретные места и боты,
# а тут общий смысл: если недавно было «выбьешь авапак», то следующее гадание не про награды вообще,
# даже если место другое (каньон, курорт, серфы — все равно «опять награда»).
MOTIFS = {
    "награды и выпадения: авапаки, костюмы, призы, подарки, золото": r"авапак|альпак|костюм|выбь|выпад|приз|награ|подар|золот|монет|сундук|колес[оа] фортун",
    "мини-игры и соревнования: гонки, серфы, каньон, сноуборд, хоккей, бои на подушках": r"гонк|серф|каньон|курорт|горнолыж|лыж|сноуборд|спуск|хокке|подушк|соревнов|турнир|лабиринт|бродилк",
    "дом и мебель": r"мебел|квартир|интерьер|редактор комнат|диван|ремонт",
    "питомцы": r"питом|зоомаг|котен|щен",
    "клубы и челленджи": r"клуб|челлендж|лиг[аеиу]|бомбардир",
    "мода, образы и красота": r"образ|наряд|стил[ья]|кутюр|салон|визаж|прическ|мод[аын]",
    "любовь и свидания": r"любов|влюб|свидан|роман|поцел|сердц|обручи|свадьб",
    "фото": r"фото",
    "уровни, опыт и рейтинг": r"уров|опыт|рейтинг|топ[ае ]",
    "сбои игры и вылеты": r"вылет|завис|лаг|загрузк|баг",
}
MOTIF_WINDOW = 5  # сколько последних гаданий (по всем беседам) помним

def recent_motifs():
    recent = list(RECENT_REPLIES)[-MOTIF_WINDOW:]
    return [m for m, rx in MOTIFS.items() if any(re.search(rx, r.lower()) for r in recent)]

def motif_blocked(text, motifs):
    t = (text or "").lower()
    return any(re.search(MOTIFS[m], t) for m in motifs)

def recent_themes():
    recent = " ".join(list(RECENT_REPLIES)[-THEME_COOLDOWN:]).lower()
    return [t for t, rx in THEMES.items() if re.search(rx, recent)]

def hot_themes():
    recent = recent_themes()
    return [t for t in THEMES if t in recent or random.random() < THEME_BASE_BLOCK]

def blocked_by_themes(text, themes):
    t = (text or "").lower()
    return any(re.search(THEMES[x], t) for x in themes)

def without_hot(items, themes, key=lambda x: x):
    kept = [x for x in items if not blocked_by_themes(key(x), themes)]
    if kept:
        return kept
    # если под запрет попало всё, убираем хотя бы то, что звучало совсем недавно
    return [x for x in items if not blocked_by_themes(key(x), recent_themes())] or items

REPEAT_STOPWORDS = set("""
тебя тебе твой твоя твое твои который которая которые будет будут очень может чтобы когда потом
только своей своим свою этот этого этой этом какой какая какие здесь сегодня завтра скоро будешь
станешь кунегунда кунегунды карты карта предсказание гадание судьба судьбы вижу видит говорят
""".split())

def overused_words():
    """Слова, которые встретились в 3 и больше из последних 10 ответов: просим их не повторять."""
    counts, sample = {}, {}
    for r in list(RECENT_REPLIES)[-10:]:
        stems = {}
        for w in re.findall(r"[а-яё]{5,}", r.lower()):
            if w not in REPEAT_STOPWORDS:
                stems.setdefault(w[:5], w)   # корень ~ первые 5 букв: повар/повара/поваром
        for st, w in stems.items():
            counts[st] = counts.get(st, 0) + 1
            sample.setdefault(st, w)
    return [sample[st] for st, c in sorted(counts.items(), key=lambda x: -x[1]) if c >= 3][:12]

def themes_rule(themes):
    rule = ""
    if themes:
        rule += "\n            не упоминай в этот раз: " + "; ".join(themes) + "."
    motifs = recent_motifs()
    if motifs:
        rule += ("\n            недавние гадания уже были про: " + "; ".join(motifs) +
                 ". в этот раз предскажи событие совсем другого рода, даже в другом месте игры не повторяй тот же смысл.")
    words = overused_words()
    if words:
        rule += "\n            эти слова ты в последнее время говорила слишком часто, не используй их и их однокоренные: " + ", ".join(words) + "."
    return rule

def pick_fresh(kind, options, keep=5):
    """Случайный вариант, который не выпадал в последние keep раз."""
    recent = _recent_picks.setdefault(kind, deque(maxlen=max(1, min(keep, len(options) - 1))))
    choices = [o for o in options if o not in recent] or list(options)
    pick = random.choice(choices)
    recent.append(pick)
    return pick

LORE_EMOJIS = ["🪶", "🕯", "🐚", "🦜", "🍵", "🌴", "🔮"]

# Вступление перед историей о себе: почему Кунегунда вдруг это рассказывает
LORE_INTROS = [
    "🎁 бонус к гаданию: тебе выпал счастливый билет, так что расскажу кое-что о себе.",
    "🍀 шар сегодня в хорошем настроении и разрешил мне поделиться секретом о себе.",
    "🎟 тебе выпала редкая карта откровения, слушай факт обо мне.",
    "✨ раз уж судьба привела тебя ко мне, вот тебе в подарок история из моей жизни.",
    "🌙 свеча догорает, а пока она горит, расскажу тебе кое-что личное.",
    "🦜 попугай Фантик проболтался бы все равно, так что лучше я сама расскажу.",
    "🧿 сегодня духи щедрые, поэтому к гаданию прилагается маленькая тайна обо мне.",
    "🎲 кубик судьбы выпал шестеркой, а это значит, что пора узнать обо мне чуть больше.",
]

def lore_phrase(lore):
    """Короткая фраза Кунегунды о себе (отдельным абзацем после гадания)."""
    sys_prompt = SYSTEM_PROMPT_BASE + f"""
            перескажи этот факт о себе от первого лица (я...), одной короткой живой фразой, как будто между делом делишься с собеседником:
            {lore}
            не больше 20 слов, без предсказаний, только о себе.
            """
    text = generate_ai_response(sys_prompt, "расскажи что-нибудь о себе.", max_sentences=2, max_chars=200)
    if not text or text in FALLBACK_RESPONSES:
        return ""
    intro = pick_fresh("lore_intro", LORE_INTROS, keep=4)
    return f"{intro}\n{random.choice(LORE_EMOJIS)} {text}"

# Необычные форматы предсказания (иногда), чтобы было оригинальнее
FORTUNE_FORMATS = [
    "в виде прогноза погоды на завтра",
    "в виде срочной новости",
    "в виде гороскопа",
    "в виде рецепта из двух шагов",
    "в виде совета старой бабушки",
    "в виде репортажа спортивного комментатора",
    "в виде смс от самой судьбы",
    "в виде маленькой загадки с ответом",
    "в виде тоста",
    "в виде объявления на столбе",
    "в виде записи из дневника кунегунды",
]
FORMAT_CHANCE = 0.2
ANGLE_CHANCE = 0.45

# Как обыграть факт: яркая эмоция или прием, чтобы не пересказывать факт как справку
FORTUNE_ANGLES = [
    "смешное преувеличение: раздуй одну деталь факта до вселенских масштабов",
    "дружеский подкол: предскажи так, чтобы слегка подколоть игрока, по-доброму",
    "трагикомедия: преподнеси как маленькую трагедию, над которой все равно смешно",
    "драма как в сериале: страсти, предательство, слезы, и все из-за этой мелочи из факта",
    "неожиданный поворот: начни как будто про одно, а закончи совсем неожиданно",
    "сочувствие с ехидцей: пожалей игрока так, что звучит как подколка",
    "восторг до визга: искренне и чересчур радуйся за игрока",
    "зловещее пророчество: скажи жутко и торжественно о совершенно пустяковой вещи",
    "сплетня: расскажи как секрет, который шепчут по всей тропикании",
    "абсурд: пусть предметы или существа из факта ведут себя как люди",
    "ревность и обида: кунегунда сама завидует или обижается на то, что ждет игрока",
    "мораль из басни: маленькая смешная история с выводом в конце",
    "спор с собственным шаром: шар показывает одно, а кунегунда с ним не согласна",
    "ностальгия: вздохни о старых временах и сравни с тем, что ждет игрока",
]

NO_MIXING_RULE = "не смешивай разные события и места: не упоминай другие акции, праздники, локации и предметы, которых нет в факте (например не путай ярмарку с зазеркальем или хэллоуином)."

# О чем предсказание
FORTUNE_MOODS = [
    "удачу и приятный сюрприз",
    "мелкую неприятность с советом, как ее пережить",
    "смешное предупреждение",
    "неожиданный поворот",
    "совет, что сделать сегодня в игре",
    "романтическую встречу или симпатию в игре",
    "что-то про дружбу или нового друга в игре",
    "приятную находку или выгоду",
]

# Игровые боты для шуточных «шипов»
# Игровые боты аватарии: имя -> кто это (описание идет только в подсказку нейросети)
NPC_INFO = {
    "вечный сосед Саша": "вечный сосед и приятель каждого игрока, никогда не съезжает; у него в квартире можно собирать мусор",
    "вечная соседка Маша": "вечная соседка и приятельница каждого игрока, никогда не съезжает; у нее в квартире можно собирать мусор",
    "официантка из кафе": "бот-официантка, разносит заказы в кафе",
    "официантка из клуба": "бот-официантка в ночном клубе",
    "бот-диджей": "диджей за пультом в ночном клубе",
    "бот-повар": "повар в кулинарии, рядом с ним игроки готовят блюда",
    "визажист из салона красоты": "бот-визажист в салоне красоты, говорит длинные монологи",
    "модельер Пьер": "известный модельер аватарии из кутюрье, создает крутые луки и сыплет умными модными словечками",
    "Жанна, помощница Пьера": "помощница модельера Пьера в кутюрье, модная и крутая, тоже любит умные словечки",
    "Алиса из парка питомцев": "продавщица в парке питомцев возле зоомагазина",
    "Жабулька": "жаба, которая появляется в аватарии на акциях",
    "куст Иннокентий": "куст, который долго стоял в сквере, а потом его превратили в статую в обновленном сквере; теперь он навсегда замурован там, и на него садятся голуби",
    "пират Джон Крюк": "пират, приплывает на день рождения аватарии (у тортуга гейм клаба пиратская тема)",
    "пиратка Мэри Рид": "пиратка, приплывает на день рождения аватарии",
    "пират Сильвер": "пират, приплывает на день рождения аватарии",
    "странник Марко": "странник вроде пирата, приплывает в аватарию на батискафе и уверяет, что тот сломался",
    "Диролиус": "старый бот из акции-коллаборации с диролом, открывал фонтан желаний; давно ушел",
    "Мистер Ди": "сменил диролиуса; ходят слухи, что он его дедушка, они очень похожи; открывает фонтан желаний, где загадывают желание и растят дерево желаний, и продает эксклюзивные новинки",
    "Вячеслав Макаров": "красавчик и импозантный телеведущий, однажды он побывал в аватарии на акции; "
                         "обязательно упомяни, что он был в аватарии, назови его красавчиком и пошути, что он хочет "
                         "пригласить игрока на свое телешоу «Шоу Аватар»",
    "Марионетка Порядка": "красивая марионетка в голубом наряде из недавней акции, наводит порядок и любит предлагать игрокам поиграть в зеркала",
    "Марионетка Порчи": "страшноватая марионетка в грибном стиле, мухоморы и грибы, из той же акции",
    "Ищущий": "летающее чудище из акции: ищет игроков, спрятавшихся в лабиринте в сундуках и шкафах, а найдя, забирает конфетки",
    "гном Тихогром": "мрачный гном dead inside с челкой на пол-лица, на хэллоуинской акции заключает сделки с игроками и охраняет портал в лабиринт",
    "суровый охранник у VIP-входа": "охранник у входа в VIP-комнату клуба",
    "лемур из VIP-комнаты": "лемур, живет в VIP-комнате клуба (это не питомец)",
}
GAME_NPCS = list(NPC_INFO)
# Боты, у которых понятный "мир" для гадания от их лица
VOICE_BOTS = ["бот-повар", "бот-диджей", "официантка из кафе", "визажист из салона красоты", "модельер Пьер",
              "Алиса из парка питомцев", "пират Джон Крюк", "странник Марко", "Мистер Ди", "гном Тихогром",
              "вечная соседка Маша", "Жабулька"]

def npc_desc(name):
    info = NPC_INFO.get(name)
    return f"{name} ({info})" if info else name
# Пара дня без пары: одиночество, неживой предмет и т.п.
LOVE_TWIST_CHANCE = 0.15
LOVE_TWISTS = ["object", "object", "alone", "self", "later", "overheat", "everyone"]
LOVE_TWIST_HEADERS = {
    "alone": "💔 пара дня: не найдена",
    "self": "🪞 твоя пара дня: ты сам(а)",
    "later": "⏳ пара дня: задерживается в пути",
    "overheat": "🔮 пара дня: шар перегрелся",
    "everyone": "💞 пара дня: вся беседа сразу",
}
LOVE_TWIST_PLOTS = {
    "alone": "сегодня пары нет: карты пророчат гордое одиночество, может даже навсегда. подай это смешно и драматично, как великую судьбу одиночки.",
    "self": "сегодня главная любовь — это он сам: влюбится в свое отражение в зеркале салона красоты или в собственную аватарку.",
    "later": "пара есть, но она застряла где-то в пути (в лифте, в лабиринте, на батискафе с марко) и придет не скоро.",
    "overheat": "шар от такого запроса перегрелся и задымился, пару разглядеть невозможно; смешно опиши, что успела увидеть до этого.",
    "everyone": "шар не смог выбрать одного и показал, что сегодня его любит вся беседа сразу, будто у него гарем поклонников.",
}
LOVE_TWIST_OFFLINE = {
    "alone": "карты разложились веером и все отвернулись. сегодня ты гордая одиночка аватарии, и это звучит величественно.",
    "self": "сегодня ты влюбишься в свое отражение в салоне красоты, и, честно говоря, есть за что.",
    "later": "твоя пара уже в пути, но застряла в лабиринте и спрашивает дорогу у куста. жди, она придет.",
    "overheat": "шар задымился, я успела разглядеть только сердечко и чей-то ник на букву, а дальше один пар.",
    "everyone": "шар не смог выбрать одного: сегодня тебя тайно обожает вся беседа сразу.",
}
LOVE_OBJECTS = [
    "статуя куста Иннокентия", "фонтан желаний", "качели у пальмы", "диско-шар в клубе", "холодильник в кулинарии",
    "зеркало в салоне красоты", "батискаф Марко", "сундук из лабиринта", "мусорный пакет из квартиры Саши",
    "подушка для боев", "барная стойка в клубе", "скамейка в сквере", "кассовый аппарат в магазине",
    "волшебный шар Кунегунды", "клубный кубок", "дерево желаний", "пиратский сундук Джона Крюка",
    "плюшевый питомец из зоомагазина", "лифт в доме", "ведро конфет с хэллоуина",
]

NPC_SHIP_CHANCE = 0.12    # в гадании: шуточный роман с игровым ботом
NPC_PAIR_CHANCE = 0.15    # в паре дня: вместо участника беседы выпадает игровой бот

# Каким тоном говорит Кунегунда (выбирается случайно, чтобы она не была все время одинаковой)
# Настроения Кунегунды: (название для логов, как она говорит). Выбираются случайно и не повторяются два раза подряд.
FORTUNE_TONES = [
    ("ворчливая", "ты не в духе и ворчишь, гадаешь будто нехотя, но точно; ворчание придумай свое, каждый раз новое"),
    ("язвительная с ухмылкой", "ты ухмыляешься и язвишь: подколи собеседника хитро и с прищуром, предсказание звучит как дружеская издевка"),
    ("задумчивая", "ты задумчивая и медленная: делаешь одну-две задумчивые паузы с многоточием, будто вглядываешься в шар и сама удивляешься увиденному"),
    ("игривая", "ты игривая и озорная: дразнишься, подмигиваешь, говоришь весело и с азартом"),
    ("сердитая", "ты сердишься, что тебя отвлекли: отвечаешь резко и коротко, с недовольством, но предсказание все равно даешь"),
    ("драматичная", "ты театральная и драматичная: преувеличиваешь, как будто решается судьба мира, с восклицаниями"),
    ("загадочная", "ты загадочная и таинственная: говоришь туманно, намеками, как настоящий оракул"),
    ("нежная", "ты неожиданно нежная и теплая, как добрая бабушка, но с легкой хитринкой"),
    ("хвастливая", "ты хвастаешься и снисходительно делишься предсказанием; похвальбу придумай свою, без фраз про то, что твой дар попадает в точку или поражает всех"),
    ("сонная", "ты сонная и ленивая, но предсказание выдаешь меткое; про сон скажи по-своему, без фраз я только проснулась и опять меня разбудили"),
]
_last_tone = {"name": None}

# Для приветствия новичков: только приятные настроения, чтобы первое впечатление было хорошим
FRIENDLY_TONES = ("задумчивая", "игривая", "драматичная", "загадочная", "нежная")

def pick_tone(friendly_only=False):
    """Случайное настроение, не такое же, как в прошлый раз. friendly_only: только приятные."""
    pool = [t for t in FORTUNE_TONES if t[0] in FRIENDLY_TONES] if friendly_only else FORTUNE_TONES
    choices = [t for t in pool if t[0] != _last_tone["name"]] or pool
    name, how = random.choice(choices)
    _last_tone["name"] = name
    return how

def load_lore():
    try:
        with open("lore.txt", "r", encoding="utf-8") as f:
            return [l.strip() for l in f if l.strip() and not l.startswith("#")]
    except FileNotFoundError:
        return []

KUNEGUNDA_LORE = load_lore()
LORE_CHANCE = 0.14  # примерно каждое седьмое гадание


# Символы, которых не должно быть в ответе: китайские, японские, корейские иероглифы и т.п.
BAD_CHARS_RE = re.compile(r"[\u0590-\u08ff\u0e00-\u0fff\u1100-\u11ff\u3000-\u9fff\uac00-\ud7af\uf900-\ufaff\uff00-\uffef]")
THINK_RE = re.compile(r"<think>.*?</think>", re.S)

def clean_ai_text(text, max_sentences, max_chars=None, finished=False, names=(), min_sentences=1):
    """Чистит ответ модели. Возвращает None, если ответ испорчен и надо спросить другую модель."""
    raw_original = text or ""
    if not text:
        return None
    text = THINK_RE.sub("", text)
    # ремарки вроде *зевает* или (вздыхает) убираем целиком
    text = re.sub(r"\*[^*]{1,60}\*", "", text)
    text = re.sub(r"\([^)]{1,60}\)", "", text)
    text = re.sub(r"[*_#`>]", "", text)  # markdown
    text = text.replace("—", ",").replace("–", ",").replace("«", "").replace("»", "").replace('"', "").replace("“", "").replace("”", "")
    text = re.sub(r"\s+", " ", text).strip().lower()
    text = re.sub(r"\s+([,.!?])", r"\1", text)
    text = re.sub(r",+", ",", text)
    # ремарки без звездочек: отдельное слово-действие от третьего лица между знаками препинания
    text = re.sub(r"(^|[,.!?…]\s*)(зевает|вздыхает|ухмыляется|ворчит|фыркает|хихикает|подмигивает|потягивается|улыбается|хмурится|задумывается)(\s*[,.!?…]+)", r"\1", text)
    text = re.sub(r"^[\s,.!?…]+", "", text)
    text = re.sub(r"\s{2,}", " ", text)
    text = text.replace(";", ".")
    text = re.sub(r"(?<![а-яё])зело(?![а-яё])", "очень", text)
    if random.random() < 0.85:  # ибо оставляем изредка
        text = re.sub(r"(?<![а-яё])ибо(?![а-яё])", "ведь", text)

    if BAD_CHARS_RE.search(text):
        print(f"⚠️ [ФИЛЬТР] В ответе иероглифы, пробуем другую модель: {text}")
        return None
    latin = [w for w in re.findall(r"[a-z]{3,}", text.lower())
             if not any(w in (n or "").lower() for n in names)]
    if latin:
        print(f"⚠️ [ФИЛЬТР] Английские слова {latin}, пробуем другую модель: {text}")
        return None
    if len(re.findall(r"[а-яё]", text)) < 0.6 * len(re.findall(r"[a-zа-яё]", text) or [1]):
        print(f"⚠️ [ФИЛЬТР] Ответ не на русском, пробуем другую модель: {text}")
        return None

    # модель сама закончила ответ, но забыла точку в конце: дописываем
    if finished and text and text[-1] not in ".!?":
        text += "."

    # оставляем только целые предложения, не больше max_sentences
    # многоточие внутри фразы (задумчивая пауза) не считаем концом предложения
    text = text.replace("…", "...")
    protected = re.sub(r"\.{2,}(?=\s*\S)", "\u2026", text)
    sentences = [x.replace("\u2026", "...") for x in re.findall(r"[^.!?]+[.!?]+", protected)]
    if not sentences:
        print(f"⚠️ [ФИЛЬТР] Ответ оборван, пробуем другую модель: {text}")
        return None
    if len(sentences) < min_sentences:
        print(f"⚠️ [ФИЛЬТР] Слишком коротко ({len(sentences)} предл., нужно от {min_sentences}), просим заново: {text}")
        return None
    text = " ".join(x.strip() for x in sentences[:max_sentences])
    if len(text) < 15:
        return None
    if max_chars and len(text) > max_chars:
        print(f"⚠️ [ФИЛЬТР] Ответ слишком длинный ({len(text)} символов), просим заново: {text}")
        return None
    return restore_name_case(raw_original, text, names)

# Бесплатный уровень: 3.5/3.1 Flash Lite по 500 запросов в день, 3.8 Flash только 20 в день
GEMINI_MODELS = [
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-3.8-flash",
]

def ask_gemini(model_name, system_instruction, user_prompt):
    """Запрос к Google Gemini (бесплатный уровень). Возвращает текст или бросает исключение."""
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent"
    body = {
        "systemInstruction": {"parts": [{"text": system_instruction}]},
        "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
        "generationConfig": {"temperature": 0.9, "maxOutputTokens": 2048},
    }
    r = requests.post(url, json=body, headers={"x-goog-api-key": GEMINI_API_KEY}, timeout=40)
    data = r.json()
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}: {data.get('error', {}).get('message', data)}")
    cand = (data.get("candidates") or [{}])[0]
    parts = cand.get("content", {}).get("parts", [])
    text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
    return text, cand.get("finishReason")

# Модели, у которых кончился лимит: не стучимся к ним зря до сброса
_model_blocked = {}   # имя модели -> время (time.time()), до которого ее пропускаем

def block_model_if_limited(model_name, err):
    msg = str(err).lower()
    if not any(k in msg for k in ("429", "quota", "resource_exhausted", "rate limit", "rate_limit", "too many")):
        return
    now = datetime.now(timezone.utc)
    if any(k in msg for k in ("perday", "per day", "per_day", "daily", "tokens per day", "tpd", "rpd")):
        # дневной лимит Gemini сбрасывается в полночь по Тихоокеанскому времени (около 08:00 UTC)
        reset = now.replace(hour=8, minute=5, second=0, microsecond=0)
        if reset <= now:
            reset += timedelta(days=1)
        until = reset.timestamp()
    else:
        until = time.time() + 70   # минутный лимит: пропускаем чуть больше минуты
    _model_blocked[model_name] = until
    print(f"⛔ [ЛИМИТ] {model_name} пропускаю до {datetime.fromtimestamp(until, timezone.utc):%d.%m %H:%M} UTC")

def model_ready(model_name):
    return _model_blocked.get(model_name, 0) <= time.time()

def ai_failed(text):
    """Нейросети не ответили и вернулась заготовка «шар закатился»."""
    return not text or text in FALLBACK_RESPONSES

def generate_ai_response(system_instruction, user_prompt, max_sentences=2, max_chars=None, names=(), min_sentences=1):
    system_instruction += "\nотвечай только на русском языке, без иностранных слов и иероглифов. не используй markdown, звездочки и списки."

    # 1. Сначала Gemini: лучше всех пишет по-русски
    if GEMINI_API_KEY:
        for model_name in GEMINI_MODELS:
            if not model_ready(model_name):
                continue
            for attempt in range(3):
                try:
                    print(f"🤖 [GEMINI] Запрос к модели {model_name} (попытка {attempt + 1})...")
                    raw, finish = ask_gemini(model_name, system_instruction, user_prompt)
                    text = clean_ai_text(raw, max_sentences, max_chars, finished=(finish == "STOP"), names=names, min_sentences=min_sentences)
                    if text:
                        text = tidy_archaic(text)
                        print(f"✅ [GEMINI УСПЕХ ({model_name})]: {text}")
                        return text
                    print(f"⚠️ [GEMINI] Плохой ответ от {model_name} (finish={finish})")
                except Exception as e:
                    print(f"❌ [GEMINI ОШИБКА ({model_name})]: {e}")
                    block_model_if_limited(model_name, e)
                    break

    # 2. Запасной вариант: Groq
    reply = generate_groq_response(system_instruction, user_prompt, max_sentences, max_chars, names, min_sentences)
    return reply if reply in FALLBACK_RESPONSES else tidy_archaic(reply)

def generate_groq_response(system_instruction, user_prompt, max_sentences=2, max_chars=None, names=(), min_sentences=1):
    if not groq_client:
        print("⚠️ [GROQ] Ключ GROQ_API_KEY отсутствует, возвращаем фолбэк.")
        return random.choice(FALLBACK_RESPONSES)

    for model_name in MODELS_FALLBACK:
        if not model_ready(model_name):
            continue
        for attempt in range(3):
            try:
                print(f"🤖 [GROQ] Запрос к модели {model_name} (попытка {attempt + 1})...")
                extra = {}
                if model_name.startswith("openai/gpt-oss"):
                    extra["reasoning_effort"] = "low"   # меньше «раздумий», меньше обрывов
                elif model_name.startswith("qwen/"):
                    extra["reasoning_format"] = "hidden"
                response = groq_client.chat.completions.create(
                    model=model_name,
                    messages=[
                        {"role": "system", "content": system_instruction},
                        {"role": "user", "content": user_prompt}
                    ],
                    temperature=0.9,
                    max_tokens=1500,  # с запасом: модели gpt-oss тратят часть токенов на раздумья
                    **extra,
                )
                choice = response.choices[0]
                text = clean_ai_text(choice.message.content, max_sentences, max_chars, finished=(choice.finish_reason == "stop"), names=names, min_sentences=min_sentences)
                if text:
                    print(f"✅ [GROQ УСПЕХ ({model_name})]: {text}")
                    return text
                print(f"⚠️ [GROQ] Плохой ответ от {model_name} (finish_reason={choice.finish_reason})")
            except Exception as e:
                print(f"❌ [GROQ ОШИБКА ({model_name})]: {e}")
                block_model_if_limited(model_name, e)
                break  # модель недоступна, переходим к следующей

    print("⚠️ [GROQ] Ни одна модель не дала нормальный ответ, выдаем случайный фолбэк.")
    return random.choice(FALLBACK_RESPONSES)

# --- 4. ВЗАИМОДЕЙСТВИЕ С VK API 5.199 ---
_user_cache = {}
_screen_names = {}

def get_screen_name(user_id):
    """Юзернейм ВК (например igor_petrov или id123)."""
    if user_id not in _screen_names:
        get_vk_user_full(user_id)
    return _screen_names.get(user_id) or f"id{user_id}"

def get_vk_user(user_id):
    """Имя и пол из профиля ВК: (имя, 'f' / 'm' / None). Пол ВК: 1 женский, 2 мужской, 0 не указан."""
    return get_vk_user_full(user_id)[:2]

def get_vk_last_name(user_id):
    return get_vk_user_full(user_id)[2]

def get_vk_user_full(user_id):
    """(имя, пол, фамилия) из профиля ВК, с кэшем."""
    if user_id in _user_cache:
        return _user_cache[user_id]
    name, sex, last = None, None, None
    if isinstance(user_id, int) and user_id < 0:
        # это не человек, а сообщество / другой бот: берем его название
        try:
            res = requests.get("https://api.vk.com/method/groups.getById", params={
                "group_ids": -user_id, "access_token": VK_GROUP_TOKEN, "v": VK_API_VERSION
            }, timeout=15).json()
            resp = res.get("response")
            groups = resp.get("groups", []) if isinstance(resp, dict) else (resp or [])
            if groups:
                name = groups[0].get("name")
            elif "error" in res:
                print(f"⚠️ [ВК ОШИБКА ИМЕНИ БОТА]: {res['error'].get('error_msg')}")
        except Exception as e:
            print(f"⚠️ [ВК ОШИБКА ИМЕНИ БОТА]: {e}")
        print(f"🤖 [БОТ] {user_id}: {name or 'название не получено'}")
        _user_cache[user_id] = (name, None, None)
        return name, None, None
    try:
        res = requests.get("https://api.vk.com/method/users.get", params={
            "user_ids": user_id, "fields": "sex,screen_name",
            "access_token": VK_GROUP_TOKEN, "v": VK_API_VERSION
        }, timeout=15).json()
        if res.get("response"):
            u = res["response"][0]
            name = u.get("first_name") or None
            last = u.get("last_name") or None
            _screen_names[user_id] = u.get("screen_name") or f"id{user_id}"
            sex = {1: "f", 2: "m"}.get(u.get("sex"))
        elif "error" in res:
            print(f"⚠️ [ВК ОШИБКА ИМЕНИ]: {res['error'].get('error_msg')}")
    except Exception as e:
        print(f"⚠️ [ВК ОШИБКА ИМЕНИ]: {e}")
    _user_cache[user_id] = (name, sex, last)
    return name, sex, last

def get_vk_user_name(user_id):
    return get_vk_user(user_id)[0] or "новичок"

NAME_PLAY_CHANCE = 0.2   # изредка Кунегунда играет с именем или фамилией
ENDEARMENT_CHANCE = 0.25  # ласковое обращение (родная, дорогая) только в каждом четвертом ответе

# Мужские имена на -а/-я и неоднозначные имена (по ним пол не определить)
MALE_A_NAMES = {"никита", "илья", "кузьма", "фома", "лука", "данила", "савва", "миша", "гоша", "паша", "дима",
    "ваня", "коля", "петя", "вова", "лёша", "леша", "гриша", "серёжа", "сережа", "толя", "витя", "федя",
    "костя", "юра", "рома", "тёма", "тема", "яша", "боря", "лёва", "лева", "стёпа", "степа", "жора", "миня",
    "вася", "гена", "дениска", "данечка", "андрюша", "алёша", "алеша", "матвейка", "ильюша", "антоша", "гоша"}
FEMALE_SOFT_NAMES = {"любовь", "нинель", "адель", "ассоль", "рахиль", "эсфирь", "даниэль", "габриэль", "мариэль", "николь"}
NEUTRAL_NAMES = {"мишель", "саша", "женя", "валя", "слава", "шура", "саня", "сашка", "женька", }

# Ники, про которых точно известно, что это девушки (например "Кс Кс")
FEMALE_NICKS = {"кс", "кс кс"}

def sex_from_name(name):
    """'m' / 'f' / None по имени. None, если имя неоднозначное или похоже на ник."""
    if not name:
        return None
    n = name.strip().lower()
    if n in FEMALE_NICKS:
        return "f"
    if not re.fullmatch(r"[а-яё]+(-[а-яё]+)?", n):
        return None  # ник на латинице, с цифрами и т.п.
    if n in NEUTRAL_NAMES:
        return None
    if n in MALE_A_NAMES:
        return "m"
    if n[-1] in "ая":
        return "f"
    if n[-1] in "бвгдзйклмнпрстфхцчшщ":
        return "m"
    if n[-1] == "ь":  # Игорь, Лазарь — мужские; Любовь, Нинель — женские
        return "f" if n in FEMALE_SOFT_NAMES else "m"
    return None

def resolve_sex(name, profile_sex):
    """Сначала пол по имени (как в нике), если не понятно, то из профиля ВК."""
    if name and name.strip().lower() in FEMALE_NICKS:
        return "f"
    if name and " " in name.strip():
        return profile_sex  # название из нескольких слов (например бот-сообщество), по нему пол не понять
    return sex_from_name(name) or profile_sex

def person_rule(name, sex, last_name=None, allow_play=True):
    """Кусок инструкции для модели: как обращаться к человеку."""
    parts = []
    if name:
        if random.random() < 0.5:
            parts.append(f"собеседника зовут {name}. начни ответ с обращения по имени, имя пиши с большой буквы.")
        else:
            parts.append(f"собеседника зовут {name}. упомяни имя один раз где-нибудь в середине или в конце ответа, не в самом начале; имя с большой буквы.")
        if allow_play and random.random() < NAME_PLAY_CHANCE:
            joke_last = f" или беззлобно пошути над фамилией {last_name}, если она смешная" if last_name and random.random() < 0.3 else ". фамилию не упоминай"
            parts.append(f"в этот раз поиграй с именем: ласково или забавно переделай его (например данил, данечка, данилушка){joke_last}. только по-доброму, без обид. если имя похоже на ник, а не на настоящее имя, используй его как есть.")
    if random.random() < ENDEARMENT_CHANCE:
        parts.append("можешь добавить одно ласковое обращение, но необычное, не родная, дорогая или милая.")
    else:
        parts.append("в этот раз без ласковых обращений вроде родная, дорогая, милая, солнышко.")
    if sex == "f":
        parts.append("это девушка: все слова о ней только в женском роде.")
    elif sex == "m":
        parts.append("это парень: все слова о нем только в мужском роде, никаких родная, дорогая, милая.")
    else:
        parts.append("пол неизвестен: обходи род, без слов вроде пошел или пошла, и без обращений родная или родной.")
    return " ".join(parts)

# Ласковые обращения: (женский, мужской, нейтральный)
GENDER_WORDS = [
    ("родная", "родной", "солнце"), ("дорогая", "дорогой", "солнце"), ("милая", "милый", "солнце"),
    ("красавица", "красавчик", "звезда"), ("голубушка", "голубчик", "солнце"),
    ("моя хорошая", "мой хороший", "солнце"), ("подруга", "дружище", "солнце"),
    ("деточка", "сынок", "солнце"), ("красотка", "красавчик", "звезда"),
]

def fix_gender_words(text, sex):
    """Исправляет ласковые обращения не в том роде (модель иногда путает)."""
    if not text:
        return text
    for f_word, m_word, n_word in GENDER_WORDS:
        if sex == "m":
            pairs = [(f_word, m_word)]
        elif sex == "f":
            pairs = [(m_word, f_word)] if m_word not in ("дружище", "сынок") else []
        else:
            pairs = [(f_word, n_word), (m_word, n_word)]
        for wrong, right in pairs:
            # только обращение: слово стоит отдельно между запятыми / в начале / перед ! . ?
            new = re.sub(rf"(^|[,!.?]\s*)({wrong})(?=\s*[,!.?]|$)", lambda m: m.group(1) + right, text)
            if new != text:
                print(f"🩹 [РОД] заменила «{wrong}» на «{right}»")
                text = new
    return text

def restore_name_case(raw, text, names):
    """Все пишется с маленькой буквы, но имена (и формы вроде Данечка) возвращаем с большой."""
    stems = {n.strip().lower()[:3] for n in names if n and len(n.strip()) >= 3}
    if not stems:
        return text
    for word in set(re.findall(r"[А-ЯЁA-Z][а-яёa-z]+", raw or "")):
        if word.lower()[:3] in stems:
            text = re.sub(rf"(?<![а-яёa-z]){re.escape(word.lower())}(?![а-яёa-z])", word, text)
    for n in names:
        if n:
            text = re.sub(rf"(?<![а-яёa-z]){re.escape(n.lower())}(?![а-яёa-z])", n, text)
    return text

def mention(user_id, text):
    """Отметка человека синей ссылкой: [id123|Данил]. У ботов (отрицательный id) просто имя текстом."""
    if not user_id or (isinstance(user_id, int) and user_id < 0):
        return text
    return f"[id{user_id}|{text}]"

INTERJECTIONS = {"ох", "ах", "эх", "ну", "ой", "ух", "хм", "так", "вот", "ладно", "итак", "привет", "здравствуй",
    "слушай", "милый", "милая", "милые", "родной", "родная", "дорогой", "дорогая", "солнце", "звезда", "ага", "фу",
    "эй", "о", "а", "да", "нет", "хорошо", "смотри", "знаешь", "погоди", "тише", "мда", "ха", "хаха", "ого", "уф"}

_LAT2CYR = [("sch", "щ"), ("sh", "ш"), ("ch", "ч"), ("zh", "ж"), ("kh", "х"), ("ts", "ц"), ("ya", "я"),
            ("yu", "ю"), ("yo", "ё"), ("ia", "я"), ("a", "а"), ("b", "б"), ("c", "к"), ("d", "д"), ("e", "е"),
            ("f", "ф"), ("g", "г"), ("h", "х"), ("i", "и"), ("j", "дж"), ("k", "к"), ("l", "л"), ("m", "м"),
            ("n", "н"), ("o", "о"), ("p", "п"), ("q", "к"), ("r", "р"), ("s", "с"), ("t", "т"), ("u", "у"),
            ("v", "в"), ("w", "в"), ("x", "кс"), ("y", "и"), ("z", "з")]

def _to_cyr(word):
    """Kira -> кира, Polya -> поля (грубо, только для сравнения имен)."""
    w = word.lower()
    if not re.search(r"[a-z]", w):
        return w
    out, i = "", 0
    while i < len(w):
        for lat, cyr in _LAT2CYR:
            if w.startswith(lat, i):
                out += cyr
                i += len(lat)
                break
        else:
            out += w[i]
            i += 1
    return out

def _name_match(word, names):
    """Похоже ли слово на имя (или его форму: Данил -> Данечка, Kira -> Кира). Для коротких имен нужно точное совпадение."""
    w = _to_cyr(word)
    for n in names:
        if not n:
            continue
        n = _to_cyr(n.strip())
        if len(n) < 3:
            if w == n:
                return True
        elif w[:3] == n[:3]:
            return True
    return False

def _drop_repeat_names(text, names, after):
    """Имя уже отмечено: убираем повторные обращения по имени дальше по тексту («..., Кира.»)."""
    head, tail = text[:after], text[after:]
    def drop(m):
        return m.group(0) if not _name_match(m.group("n"), names) else (m.group("end") or "")
    tail = re.sub(r",\s*(?P<n>[А-ЯЁA-Z][а-яёa-z]+)(?P<end>[.!?…])", drop, tail)
    tail = re.sub(r"(?P<pre>(?:^|[.!?…]\s+))(?P<n>[А-ЯЁA-Z][а-яёa-z]+),\s*(?P<end>)",
                  lambda m: m.group(0) if not _name_match(m.group("n"), names) else m.group("pre"), tail)
    return head + tail

def tag_person(reply, user_id, names, label=None, prepend=True):
    """Делает первое обращение к человеку в ответе отметкой (синей ссылкой).
    Ищет имя или его форму (Данил, Данечка), иначе первое слово перед запятой (ник, переделанный моделью).
    label: что показать в ссылке вместо найденного слова (например @юзернейм)."""
    if not user_id or not reply:
        return reply
    first = next((n for n in names if n), None)
    for m in re.finditer(r"[А-ЯЁA-Zа-яёa-z][А-ЯЁA-Zа-яёa-z0-9_]*", reply):
        if _name_match(m.group(0), names):
            shown = m.group(0) if m.group(0)[0].isupper() else (first or m.group(0))
            tagged = reply[:m.start()] + mention(user_id, label or shown)
            return _drop_repeat_names(tagged + reply[m.end():], names, len(tagged))
    # ответ начинается с обращения "микола," — модель переделала ник, заменяем это слово на отметку
    m = re.match(r"^([^\s,.!?\[\]|]{1,25}),", reply)
    if m and first and m.group(1).lower() not in INTERJECTIONS:
        return mention(user_id, label or first) + reply[m.end(1):]
    if not prepend or not first:
        return reply
    return f"{mention(user_id, label or first)}, {reply}"

THINKING_PHRASES = [
    "🔮 {name}смотрю в шар, погоди минутку...",
    "🔮 {name}тасую карты, не торопи судьбу...",
    "🔮 {name}шар мутнеет, сейчас прояснится...",
    "🔮 {name}зажигаю свечи, духи уже шепчутся...",
    "🔮 {name}раскладываю карты, не дыши...",
]

def edit_vk_message(peer_id, cmid, message_text):
    """Заменяет текст уже отправленного сообщения. Возвращает True, если получилось."""
    try:
        res = requests.post("https://api.vk.com/method/messages.edit", data={
            "peer_id": peer_id, "conversation_message_id": cmid,
            "message": message_text, "keep_forward_messages": 1,
            "access_token": VK_GROUP_TOKEN, "v": VK_API_VERSION
        }, timeout=40).json()
        if "error" in res:
            print(f"⚠️ [ВК] Не удалось заменить сообщение: {res['error'].get('error_msg')}")
            return False
        print(f"✏️ [ВК] Сообщение {cmid} заменено на предсказание")
        return True
    except Exception as e:
        print(f"⚠️ [ВК] Не удалось заменить сообщение: {e}")
        return False

def send_vk_message(peer_id, message_text, reply_to_cmid=None):
    """Отправляет сообщение. Возвращает conversation_message_id отправленного сообщения (или None)."""
    if not message_text:
        message_text = random.choice(FALLBACK_RESPONSES)

    if not VK_GROUP_TOKEN:
        print("❌ [ВК] VK_GROUP_TOKEN не задан на Render, отправить сообщение невозможно!")
        return

    print(f"📤 [ВК ОТПРАВКА] В peer_id={peer_id}: '{message_text}'")

    params = {
        "peer_ids": peer_id,  # с peer_ids ВК возвращает conversation_message_id, чтобы потом заменить текст
        "message": message_text,
        "random_id": random.randint(1, 2**31 - 1),
        "access_token": VK_GROUP_TOKEN,
        "v": VK_API_VERSION
    }
    # В беседах reply_to не работает для сообществ, ответ делается через forward
    if reply_to_cmid:
        params["forward"] = json.dumps({
            "peer_id": peer_id,
            "conversation_message_ids": [reply_to_cmid],
            "is_reply": 1
        })

    try:
        res = requests.post("https://api.vk.com/method/messages.send", data=params, timeout=40).json()
        if "error" in res and reply_to_cmid:
            print(f"⚠️ [ВК] Ответ с цитатой не прошёл ({res['error'].get('error_msg')}), шлём без цитаты")
            params.pop("forward", None)
            res = requests.post("https://api.vk.com/method/messages.send", data=params, timeout=40).json()
        if "error" in res:
            print(f"❌ [ВК ОШИБКА ОТПРАВКИ] код {res['error'].get('error_code')}: {res['error'].get('error_msg')}")
            return None
        print(f"📬 [ВК] Отправлено: {res}")
        resp = res.get("response")
        if isinstance(resp, list) and resp:
            return resp[0].get("conversation_message_id")
    except Exception as e:
        print(f"❌ [ВК КРИТИЧЕСКАЯ ОШИБКА ОТПРАВКИ]: {e}")
    return None

def is_fortune_command(text):
    """Команда срабатывает на: гадать, .гадать, /гадать, !гадать, а также с упоминанием бота."""
    t = re.sub(r"\[(club|public)\d+\|[^\]]*\]", "", text)  # убираем упоминание [club123|кунегунда]
    t = t.strip(" ,.!/")
    return t == "гадать" or t.startswith("гадать ")

# Постоянная часть приветствия: что умеет Кунегунда
BOT_HELP_TEXT = """✨ что я умею:

🃏 напиши «гадать», и я загляну в шар и сделаю тебе предсказание про аватарию. до 3 гаданий в день.

💘 напиши «суженый» или «суженая», и я найду тебе пару дня среди участников беседы. раз в день.

🎁 раз в 3 дня вечером я дарю всей беседе волшебный артефакт: целые сутки он меняет гадания и пары дня для всех. напиши «дары», чтобы узнать, какой сейчас, или «коллекция», чтобы посмотреть, какие уже были.

👋 новичков в беседе встречаю сама и делаю им бесплатный расклад.

⚠️ чтобы я видела все ваши сообщения, сделайте меня администратором беседы."""

# Сюжеты приветственного гадания: что может случиться с новичком в беседе клуба по аватарии
NEWCOMER_CHAT_SCENES = [
    "его первое сообщение соберет кучу реакций и сердечек",
    "он отправит мем, который беседа будет вспоминать еще месяц",
    "его стикер станет местным мемом и его будут слать все подряд",
    "ночью в беседе завяжется переписка, и он не заметит, как наступит утро",
    "кто-то в беседе тайно влюбится в его аватарку",
    "в беседе ему кто-то предложит обручиться в игре",
    "его позовут вместе пройти клубный челлендж, и он принесет клубу очки",
    "он станет звездой ближайшего клубного конкурса",
    "его позовут в игре на клубную тусовку, и он придет в самом нелепом образе",
    "его фото из игры попадет в беседу и наберет больше всех реакций",
    "он случайно отправит голосовое не туда, и беседа будет хохотать",
    "он выиграет спор в беседе, и проигравший будет должен ему подарок в игре",
    "его выберут ответственным за мемы клуба",
    "в беседе появится шутка про него, и она будет доброй и вечной",
    "клуб устроит ему посвящение в новички с подарками",
    "он первым узнает новость про обновление аватарии и станет героем беседы",
    "он вместе с клубом поднимет клуб в рейтинге",
    "его ник будут путать с чьим-то, и из этого выйдет смешная история",
    "в беседе он найдет напарника для гонок или сноуборда, и они будут непобедимы",
    "в беседе ему признаются в симпатии смайликами",
    "он устроит в беседе опрос, и все будут спорить до полуночи",
    "его похвалят за самый красивый наряд на клубном фото",
    "он победит в беседе в викторине про аватарию",
    "лидер клуба отметит его в беседе за активность",
    "он станет любимчиком всех ботов в беседе",
    "в беседе начнется флешмоб, и запустит его именно он",
    "в беседе ему подарят виртуальный букет, и он не будет знать, от кого",
    "клуб соберется на свадьбу в игре, и его позовут свидетелем",
    "он поучаствует в клубной битве, и его ход решит исход",
    "в его честь в беседе устроят смайлик-дождь",
    "он найдет тут друзей, которые будут спорить, кто из них его лучший друг",
    "ему тут так понравится, что телефон будет просить пощады от уведомлений",
    "он станет здесь своим быстрее, чем остынет чай",
    "у него появится друг, с которым они будут понимать друг друга с одного смайлика",
    "беседа так его полюбит, что без него в ней станет подозрительно тихо",
    "он придет на минутку, а останется навсегда, и шар уже видит, как он пишет «доброе утро» всем",
]

# Чем Кунегунда начинает приветственное гадание
NEWCOMER_RITUALS = [
    ("🔮 по старой традиции гадаю новичку на удачу...", "в магическом шаре"),
    ("🃏 вытягиваю для тебя первую карту...", "на картах таро (ты вытянула карту, назови какую)"),
    ("✨ заглядываю в шар, что он покажет про тебя...", "в магическом шаре"),
    ("🕯 зажигаю свечу для нового гостя и смотрю...", "по пламени и воску свечи"),
    ("☕ гадаю тебе на кофейной гуще с порога...", "на кофейной гуще (ты видишь узор в чашке)"),
]

def tidy_newcomer_text(text, user_name):
    """Чистка приветствия: Кунегунда говорит о себе в женском роде, без старинных слов,
    и не повторяет имя новичка в гадании (его уже отметили выше)."""
    if not text:
        return text
    text = re.sub(r"(?<![а-яё])рад(?![а-яё])", "рада", text)
    text = re.sub(r"(?<![а-яё])Рад(?![а-яё])", "Рада", text)
    for old, new in (("сию", "эту"), ("сей", "этот"), ("сия", "эта"), ("сие", "это"), ("авось", ""), ("чую", ""), ("ныне", "теперь")):
        text = re.sub(rf"(?<![а-яёА-ЯЁ])[,\s]*{old}(?![а-яё])", f" {new}" if new else "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+([,.!?…])", r"\1", text)
    text = re.sub(r",\s*([.!?…])", r"\1", text)
    text = re.sub(r"\s{2,}", " ", text).strip()
    return text

def strip_leading_name(text, user_name):
    """'Игорь, родной мой, загляни...' -> 'загляни...'"""
    if not text or not user_name:
        return text
    m = re.match(rf"\s*{re.escape(user_name)}[а-яё]*(?:\s*,\s*|\s+)((?:[а-яё]+\s*){{0,3}},\s*)?", text, flags=re.IGNORECASE)
    if m:
        text = text[m.end():]
        text = text[:1].lower() + text[1:]
    return text

# Короткая подсказка новичку отдельным абзацем
NEWCOMER_HELP = """🃏 напиши «гадать», и я сделаю тебе предсказание (до 3 в день).
💘 напиши «суженый» или «суженая», и я найду тебе пару дня в беседе.
🎁 раз в 3 дня я дарю всей беседе волшебный артефакт, напиши «дары»."""

LOVE_WORDS = ("суженый", "суженая", "суженного", "суженую")

def is_love_command(text):
    """Пара дня: срабатывает на слова суженый / суженая (можно с точкой, ! и упоминанием бота)."""
    t = re.sub(r"\[(club|public)\d+\|[^\]]*\]", "", text).strip(" ,.!/?")
    return t in LOVE_WORDS or any(t.startswith(w + " ") for w in LOVE_WORDS)

love_used = {}  # user_id -> дата, когда уже искали пару (раз в день)

LOVE_KEYWORDS = ("свад", "отношен", "влюб", "любв", "любов", "сердц", "супруг", "семь", "романт", "пар", "танц", "подар", "приятел", "друз")

def love_facts():
    facts = [f for f in AVATARIA_FACTS if any(k in (f[0] + " " + f[1]).lower() for k in LOVE_KEYWORDS)] or AVATARIA_FACTS
    return without_hot(facts, CURRENT_HOT["themes"], key=lambda f: f[0] + " " + f[1])

# Смешные и милые сюжеты для пары дня (берется один, не повторяется подряд)
LOVE_SCENARIOS = [
    "они случайно начнут бой подушками, а закончат его общим селфи",
    "один подарит другому авапаку, а она убежит к третьему",
    "они вместе заблудятся в лабиринте и даже не захотят выходить",
    "на катке они попробуют станцевать медляк и дружно упадут",
    "в кулинарии они не поделят последний кусок торта и разделят его пополам",
    "в редакторе комнат они полчаса будут спорить, куда поставить диван",
    "в фотостудии у них выйдет самое смешное парное фото дня",
    "на подиуме кутюрье они случайно наденут одинаковые наряды",
    "в бродилке легенда о зео они будут болеть друг за друга сильнее, чем за себя",
    "на свадебной локации жабулька станет их свидетелем",
    "один закидает другого приколами, а тот ответит фейерверком",
    "они вместе пойдут кормить сурикатов и не поделят банку с жуками",
    "на танцполе в клубе диджей поставит им их песню",
    "в гонках на машинах один специально пропустит другого вперед",
    "они будут вместе ждать конца вечной загрузки и подружатся окончательно",
    "в челлендже клубов они будут кидать торты на перегонки",
    "на горнолыжке один свалится в сугроб, а второй ляжет рядом делать снежного ангела",
    "в зоопарке лемур утащит у одного сердечко, а второй полезет его спасать",
    "на пиратском корабле они вместе найдут сундук, а внутри окажется одна валентинка на двоих",
    "в кафе официантка перепутает заказ и принесет им один коктейль с двумя трубочками",
    "в салоне красоты один сделает новую прическу, а второй весь вечер не сможет отвести глаз",
    "на пляже они построят замок из песка, и волна смоет только одну башню",
    "на гонках на серфах они будут так смотреть друг на друга, что оба придут последними",
    "в своих комнатах они поставят одинаковые кровати и сделают вид, что это совпадение",
    "один отправит другому подарок без подписи, но все сразу догадаются от кого",
    "они весь вечер будут обмениваться смайликами в чате и никто не поймет, о чем речь",
    "в клубе они проиграют все раунды, зато будут сидеть рядом на скамейке запасных",
    "на свидании в кафе у них закончатся монетки, и они разделят один пончик",
    "они сделают одинаковые статусы и будут отрицать, что договорились",
    "в фотостудии один моргнет на каждом кадре, а второй сохранит все фото",
    "на катке один научит другого кататься задом наперед и сам же врежется в бортик",
    "диджей объявит белый танец, и они пригласят друг друга одновременно",
    "в лабиринте один найдет выход и все равно вернется за вторым",
    "на подиуме один споткнется, а второй сделает вид, что так и было задумано",
    "в салюте на площади у них взорвется фейерверк в форме сердечка",
    "они вместе пойдут на свадебную локацию просто посмотреть и случайно поймают букет",
    "один напишет второму стишок с ошибками, и это будет лучший стишок в аватарии",
    "на ферме у питомцев они дадут общему питомцу два разных имени и будут спорить до ночи",
    "в кулинарии один сожжет пирог, а второй скажет, что так даже вкуснее",
    "они устроят дуэль подушками, а закончат перемирием с какао",
    "у одного в комнате появится фото второго, и он скажет, что это просто декор",
    "в бродилке они разделятся, чтобы быстрее пройти, и будут скучать уже на втором уровне",
    "кто-то из клуба начнет их шипперить, и они будут возмущаться, но слишком довольно",
]

# Какие у пары отношения (третий источник сюжета, чтобы предсказания не были одинаковыми)
LOVE_DYNAMICS = [
    "один уже давно тайно влюблен, а второй пока ничего не замечает",
    "они соперники в клубе, но сегодня начнут нравиться друг другу",
    "у них будет первая смешная ссора и очень быстрое примирение",
    "любовь с первого клика: один зайдет в локацию, и все станет понятно",
    "их дружба сегодня станет чуточку больше, чем дружба",
    "один будет ревновать другого к игровому боту",
    "они будут стесняться и разговаривать только через третьего человека",
    "второй сделает первый шаг, хотя все ждали этого от первого",
    "они будут делать вид, что терпеть друг друга не могут, но все в беседе всё видят",
    "один будет весь день ставить лайки другому и делать вид, что случайно",
    "у них будет свой секретный смайлик, понятный только им двоим",
    "это пара, про которую в беседе будут сплетничать еще неделю",
    "они встретятся в самый неудачный момент, и это будет самый удачный момент дня",
    "один пообещает больше не писать первым и сдастся через пять минут",
]
LOVE_STYLES = [
    "как сериал или мыльная опера", "как свадебный тост", "как прогноз погоды на любовь",
    "как срочную новость", "как спортивный репортаж", "как гороскоп совместимости",
    "просто и мило", "очень смешно, почти абсурдно", "как сплетню подружки по секрету",
    "как объявление в чате клуба", "как трейлер к фильму про любовь", "как отчет купидона начальству",
    "как переписку двух влюбленных", "как подсказку для квеста", "с легкой ревнивой ноткой самой Кунегунды",
]
LOVE_STYLE_CHANCE = 0.55   # в остальных случаях просто живо, без особой формы

LOVE_HEADERS_PAIR = ["💘 пара дня", "💞 судьба сегодня связала", "🏹 купидон не промахнулся", "💌 пара дня по версии шара",
                     "🔮 карты сложили пару", "💘 сегодняшняя парочка"]
LOVE_HEADERS_ONE = ["💘 твоя пара дня: {p}", "🏹 стрела купидона попала в: {p}", "💌 сегодня твоя половинка: {p}",
                    "💞 судьба связала тебя с: {p}", "🔮 шар показал твою пару: {p}"]
LOVE_HEADERS_FOR = ["💘 пара дня для {m}", "🏹 купидон выбрал пару для {m}", "💌 половинка дня для {m}"]

LOVE_THINKING = [
    "💘 {name}смотрю, чье сердце сегодня бьется в такт с твоим...",
    "💘 {name}раскладываю карты на любовь, не подглядывай...",
    "💘 {name}шар розовеет, сейчас увижу твою пару дня...",
    "🏹 {name}купидон уже прицеливается, держись...",
    "💌 {name}листаю список беседы и краснею...",
    "🔮 {name}спрашиваю у звезд, с кем у тебя сегодня искра...",
    "💞 {name}перемешиваю сердечки в шаре, секунду...",
]

# Готовые ответы на повторную попытку найти пару в тот же день (нейросеть не тратим)
LOVE_USED_REPLIES = [
    "{name}, что, сегодняшняя пара не понравилась? купидон уже ушел домой, приходи завтра.",
    "{name}, второй раз за день любовь не раздаю, а то сердце треснет, как зеркало в Зазеркалье.",
    "{name}, попугай Фантик говорит, что ты жадничаешь. одна пара в день, остальное завтра.",
    "{name}, шар покраснел от смущения и отказывается показывать вторую пару. жди утра.",
    "{name}, судьба не автомат с конфетами, дважды не крутится. завтра попробуем снова.",
    "{name}, я тебе уже нашла половинку, а ты уже ищешь третинку? приходи завтра.",
    "{name}, у купидона закончились стрелы, он пошел их точить до завтра.",
    "{name}, ох уж эта любвеобильность. карты на сегодня закрыты, приходи завтра.",
    "{name}, даже на свадебной локации столько не женятся. одна пара в день, ни одной больше.",
    "{name}, свечи на любовь уже догорели, новые зажгу только завтра.",
]

def love_per_day(user_id):
    return max([LOVE_PER_DAY_BY_CODE.get(c, 1) for c in codes_of(user_id)] or [1])

def mirror_second_try(user_id, today):
    """Ключ к счастью / зелье забвения: дополнительные пары дня."""
    day, used = _love_extra_used.get(user_id, (None, 0))
    if day != today:
        used = 0
    if 1 + used < love_per_day(user_id):
        _love_extra_used[user_id] = (today, used + 1)
        print(f"🔑 [ДАРЫ] Дополнительная пара дня для {user_id} ({used + 2} из {love_per_day(user_id)})")
        return True
    return False

def check_and_mark_love(user_id):
    """True, если сегодня пару еще не искали (и сразу отмечаем). Хранится в Supabase, таблица love_limits."""
    if str(user_id) in LIMIT_EXEMPT_IDS:
        print(f"🧪 [ТЕСТ] Лимит пары дня для user_id={user_id} отключен (LIMIT_EXEMPT_IDS).")
        return True
    today = msk_now().strftime("%Y-%m-%d")
    if supabase:
        try:
            res = supabase.table("love_limits").select("*").eq("user_id", user_id).execute()
            if res.data and str(res.data[0].get("last_date")) == today:
                return mirror_second_try(user_id, today)
            supabase.table("love_limits").upsert({"user_id": user_id, "last_date": today}).execute()
            return True
        except Exception as e:
            print(f"⚠️ [SUPABASE] love_limits недоступна, считаю в памяти: {e}")
    if love_used.get(user_id) == today:
        return mirror_second_try(user_id, today)
    love_used[user_id] = today
    return True

_chat_titles = {}

def get_chat_title(peer_id):
    """Название беседы из ВК (кэшируется). None, если не удалось."""
    if peer_id in _chat_titles:
        return _chat_titles[peer_id]
    title = None
    try:
        res = requests.post("https://api.vk.com/method/messages.getConversationsById", data={
            "peer_ids": peer_id, "access_token": VK_GROUP_TOKEN, "v": VK_API_VERSION
        }, timeout=20).json()
        items = (res.get("response") or {}).get("items") or []
        if items:
            title = (items[0].get("chat_settings") or {}).get("title")
        elif "error" in res:
            print(f"⚠️ [ВК] Не удалось узнать название беседы: {res['error'].get('error_msg')}")
    except Exception as e:
        print(f"⚠️ [ВК] Ошибка названия беседы: {e}")
    print(f"💬 [БЕСЕДА] {peer_id}: {title or 'название неизвестно'}")
    if title:
        _chat_titles[peer_id] = title
    return title

GREETING_ANGLES = [
    "с кем новичок здесь подружится",
    "какие веселые игры и розыгрыши ждут его в этой беседе",
    "какие смешные моменты и мемы ему здесь предстоят",
    "как беседа станет ему вторым домом",
    "какие приключения в аватарии он найдет вместе с участниками",
    "какая уютная атмосфера и душевные разговоры его тут ждут",
    "как он станет здесь своим и звездой беседы",
]

def get_chat_members(peer_id):
    """Люди в беседе: [(id, имя, фамилия, пол)]. Нужно, чтобы бот был админом беседы."""
    try:
        res = requests.post("https://api.vk.com/method/messages.getConversationMembers", data={
            "peer_id": peer_id, "fields": "sex",
            "access_token": VK_GROUP_TOKEN, "v": VK_API_VERSION
        }, timeout=20).json()
        if "error" in res:
            print(f"⚠️ [ВК] Не удалось получить участников беседы: {res['error'].get('error_msg')}")
            return []
        out = []
        for p in res["response"].get("profiles", []):
            if p.get("deactivated"):
                continue
            out.append((p["id"], p.get("first_name"), p.get("last_name"), {1: "f", 2: "m"}.get(p.get("sex"))))
        return out
    except Exception as e:
        print(f"⚠️ [ВК] Ошибка участников беседы: {e}")
        return []

def handle_love(peer_id, from_id, cmid):
    name, profile_sex, last_name = get_vk_user_full(from_id)
    sex = resolve_sex(name, profile_sex)
    who_tag = mention(from_id, name) if name else "дорогуша"

    if peer_id < 2000000000:
        send_vk_message(peer_id, "пару дня я ищу только в беседе, позови меня туда, где есть из кого выбирать.", reply_to_cmid=cmid)
        return

    members = [m for m in get_chat_members(peer_id) if m[0] != from_id]
    if not members:
        send_vk_message(peer_id, f"{who_tag}, шар не видит, кто здесь есть. сделайте меня админом беседы, и я найду пару.", reply_to_cmid=cmid)
        return

    if not check_and_mark_love(from_id):
        print(f"💘 [ПАРА ДНЯ] {name} уже искал(а) пару сегодня, отвечаю заготовкой")
        send_vk_message(peer_id, random.choice(LOVE_USED_REPLIES).format(name=who_tag) + "\n\n💘 новую пару дня я найду после полуночи по МСК.", reply_to_cmid=cmid)
        return

    thinking = random.choice(LOVE_THINKING).format(name=f"{who_tag}, " if name else "")
    placeholder_cmid = send_vk_message(peer_id, thinking, reply_to_cmid=cmid)

    CURRENT_HOT["themes"] = hot_themes()

    # Иногда вместо пары: одиночество, неживой предмет и прочие безысходности
    love_codes = codes_of(from_id)
    twist_chance = 0 if "love_real" in love_codes else (0.5 if "love_cursed" in love_codes else LOVE_TWIST_CHANCE)
    if random.random() < twist_chance:
        twist = pick_fresh("love_twist", LOVE_TWISTS, keep=4)
        tone = pick_tone()
        if twist == "object":
            obj = pick_fresh("love_object", without_hot(LOVE_OBJECTS, CURRENT_HOT["themes"]), keep=10)
            header = f"💘 твоя пара дня: {obj} (неживой предмет)"
            plot = f"сегодня {name or 'игрок'} безнадежно влюбится в неживой предмет из аватарии: {obj}. опиши этот роман смешно и трогательно."
        else:
            header = LOVE_TWIST_HEADERS[twist].replace("сам(а)", {"m": "сам", "f": "сама"}.get(sex, "ты же"))
            plot = LOVE_TWIST_PLOTS[twist]
        print(f"💘 [ПАРА ДНЯ] {name}: вместо пары '{twist}'")
        sys_prompt = SYSTEM_PROMPT_BASE + f"""
            тебя попросили найти пару дня для {name or 'игрока'} ({'парень' if sex == 'm' else 'девушка' if sex == 'f' else 'пол неизвестен, обходи род'}), но карты показали другое.
            {plot}
            это шутка с юмором, но по-доброму, без настоящей грусти и обидных слов. твое настроение: {tone}.
            не больше 2 коротких предложений, не больше 35 слов. обращение на ты, имя не пиши.
            {avoid_repeats_rule(from_id)}
            """
        reply = generate_ai_response(sys_prompt, "найди мне пару дня.", max_sentences=2, max_chars=300, names=(name, last_name))
        if ai_failed(reply):
            reply = (f"сегодня твое сердце украдет {obj}. роман будет бурный, хоть и очень молчаливый." if twist == "object"
                     else LOVE_TWIST_OFFLINE[twist])
        reply = fix_gender_words(reply, sex)
        remember_reply(from_id, reply)
        text = f"{header}\n{who_tag}, {reply}"
        if not (placeholder_cmid and edit_vk_message(peer_id, placeholder_cmid, text)):
            send_vk_message(peer_id, text, reply_to_cmid=cmid)
        return

    npc_chance = 0 if "love_real" in love_codes else (1 if "love_cursed" in love_codes else NPC_PAIR_CHANCE)
    npc = random.choice(without_hot(GAME_NPCS, CURRENT_HOT["themes"])) if random.random() < npc_chance else None
    if npc:
        pid, pname, plast, psex = None, npc, None, None
    else:
        pid, pname, plast, psex = random.choice(members)
        psex = resolve_sex(pname, psex)
    tone = pick_tone()
    style = pick_fresh("love_style", LOVE_STYLES, keep=6) if random.random() < LOVE_STYLE_CHANCE else "живо и понятно, своими словами"
    source = random.random()
    if source < 0.45:
        scenario = pick_fresh("love_scenario", LOVE_SCENARIOS, keep=20)
        about = f"сюжет: {scenario}."
    elif source < 0.75:
        dynamic = pick_fresh("love_dynamic", LOVE_DYNAMICS, keep=8)
        place = random.choice(["кафе", "каток", "пляж", "зоопарк", "клуб", "горнолыжка", "фотостудия", "свадебная локация",
                               "своя комната", "салон красоты", "пиратский корабль", "лабиринт", "танцпол"])
        about = f"какие у них отношения: {dynamic}. место в аватарии: {place}."
    else:
        topic, fact = random.choice(love_facts())
        fact, focus = split_list_fact(fact)
        about = f"связано с этим фактом из игры:\n            тема: {topic}\n            факт: {fact}" + (f"\n            главное: {focus}, остальное из факта не упоминай." if focus else "")
    print(f"💘 [ПАРА ДНЯ] {name} + {pname} | {about} | стиль: {style} | тон: {tone}")

    def who(n, sx):
        return {"m": f"{n} (парень)", "f": f"{n} (девушка)"}.get(sx, f"{n} (пол неизвестен, обходи род)")

    sys_prompt = SYSTEM_PROMPT_BASE + f"""
            ты определяешь пару дня в беседе: {who(name or 'игрок', sex)} и {npc_desc(pname) + ' — это игровой бот аватарии, сделай шуточный шип' if npc else who(pname or 'участник', psex)}.
            напиши оригинальное романтическое предсказание для этой пары в игре аватария, {style}.
            {about}

            правила:
            1. упомяни оба имени ровно один раз каждое, имена пиши с большой буквы. не пиши фразу вроде пара дня это, сразу переходи к предсказанию.
            2. только невинная романтика в игре: симпатия, прогулка, танец, подарок, свидание в игре, игровая свадьба. ничего взрослого.
            3. твое настроение сейчас: {tone}. но к паре по-доброму, никого не высмеивай.
            4. не больше 2 коротких предложений, не больше 35 слов.
            5. это предсказание о будущем. {NO_MIXING_RULE}
            6. будь оригинальной и неожиданной, никаких банальностей вроде вас ждет любовь и счастье.
            {avoid_repeats_rule(from_id)}
            """
    reply = generate_ai_response(sys_prompt, "найди нам пару дня.", max_sentences=2, max_chars=300,
                                 names=(name, last_name, pname, plast))
    if ai_failed(reply):
        # нейросети молчат: берем готовый сюжет, без имен (пару покажет заголовок)
        print("⚠️ [ПАРА ДНЯ] Нейросети не ответили, беру готовый сюжет")
        reply = "карты шепчут: " + pick_fresh("love_scenario", LOVE_SCENARIOS, keep=20) + "."
    remember_reply(from_id, reply)
    reply = tag_person(reply, from_id, (name, last_name), prepend=False)
    if not npc:
        reply = tag_person(reply, pid, (pname, plast), prepend=False)
    me_tagged = mention(from_id, "x").split("|")[0] in reply if from_id > 0 else (name or "") in reply
    partner_tagged = npc or mention(pid, "x").split("|")[0] in reply
    partner_tag = pname if npc else mention(pid, pname or 'кто-то')
    if me_tagged and partner_tagged:
        text = f"{pick_fresh('love_header', LOVE_HEADERS_PAIR, keep=3)}\n{reply}"
    elif me_tagged:
        text = pick_fresh('love_header1', LOVE_HEADERS_ONE, keep=3).format(p=partner_tag) + f"\n{reply}"
    elif partner_tagged:
        text = pick_fresh('love_header2', LOVE_HEADERS_FOR, keep=2).format(m=mention(from_id, name or 'тебя')) + f"\n{reply}"
    else:
        partner_tag = pname if npc else mention(pid, pname or 'кто-то')
        text = f"💘 пара дня: {mention(from_id, name or 'ты')} + {partner_tag}\n{reply}"
    if "love_match" in love_codes:
        pair = sorted([from_id, pid or hash(pname)])
        text += f"\n💞 совместимость: {day_rng(pair[0], pair[1], 'match').randint(42, 100)}%"
    if "love_match" in love_codes:
        text += f"\n🎯 задание для пары: {random.choice(LOVE_QUESTS)}"
    if not (placeholder_cmid and edit_vk_message(peer_id, placeholder_cmid, text)):
        send_vk_message(peer_id, text, reply_to_cmid=cmid)

# --- 5. ОБРАБОТКА СОБЫТИЙ В ФОНЕ ---
def process_event_async(data):
    try:
        print("\n-------------------- [ФОНОВЫЙ ПОТОК СТАРТ] --------------------")
        
        obj = data.get('object', {})
        msg = obj.get('message', obj)
        
        peer_id = msg.get('peer_id')
        from_id = msg.get('from_id')
        text = msg.get('text', '').strip().lower()
        cmid = msg.get('conversation_message_id')
        action = msg.get('action') or {}

        print(f"📩 [ДАННЫЕ] peer_id={peer_id}, from_id={from_id}, cmid={cmid}, text='{text}'")
        note_activity(peer_id, from_id)
        _gift_ctx.peer = peer_id
        _gift_ctx.voice_bot = None

        # 1. Приглашение в беседу
        if action.get('type') in ['chat_invite_user', 'chat_invite_user_by_link']:
            invited_id = action.get('member_id') or from_id or 0  # по ссылке member_id нет, пришедший = автор события
            print(f"🎉 [СОБЫТИЕ] Добавлен участник: invited_id={invited_id}")

            if invited_id < 0:
                sys_prompt = SYSTEM_PROMPT_BASE + """
                расскажи о себе: ты гадалка кунегунда, долго жила в пещерах тропикании, но решила вылезти к людям и помогать им своими магическими силами.
                только поприветствуй беседу и коротко представься, правила и команды не перечисляй, их добавят отдельно.
                это первое знакомство: будь приветливой и обаятельной, никакой грубости и ворчания.
                """
                usr_prompt = "тебя только что добавили в беседу, поприветствуй всех и коротко представься, 2 предложения."
                intro = generate_ai_response(sys_prompt, usr_prompt, max_sentences=2, max_chars=260)
                if ai_failed(intro):
                    intro = "привет всем! я гадалка кунегунда, долго жила в пещерах тропикании и пришла к вам гадать про аватарию."
                reply = f"@all 🔮 {intro}\n\n" + BOT_HELP_TEXT
                send_vk_message(peer_id, reply)
                return

            user_name, user_sex, user_last = get_vk_user_full(invited_id)
            user_sex = resolve_sex(user_name, user_sex)
            print(f"👤 [НОВИЧОК] {user_name or 'имя не получено'}, пол: {user_sex or 'неизвестен'}")
            user_name = user_name or "новичок"
            tone = pick_tone(friendly_only=True)
            print(f"🎭 [ТОН ПРИВЕТСТВИЯ] {tone}")
            chat_title = get_chat_title(peer_id)
            chat_info = (f"беседа называется: {chat_title}. можешь назвать ее естественно, своими словами или по названию."
                         if chat_title else "название беседы неизвестно, говори просто про эту беседу.")
            who = person_rule(user_name, user_sex, user_last, allow_play=False)

            # 1) короткое приветствие и представление
            hello_prompt = SYSTEM_PROMPT_BASE + f"""
            в беседу пришел новичок. напиши ровно 2 очень коротких теплых предложения, в каждом не больше 12 слов:
            1) поприветствуй его по имени и обязательно упомяни саму беседу, куда он пришел;
            2) представься и немного расскажи, откуда ты: ты гадалка кунегунда, долго жила в пещерах тропикании
               и вылезла к людям, чтобы помогать им своими магическими силами.
            {chat_info}
            никаких предсказаний, советов и пожеланий в этих предложениях.
            это первое знакомство: будь приветливой, никакого ворчания и подколов. обращение на ты. {who}
            ты девушка, о себе говори в женском роде (рада, жила, вылезла).
            пиши простыми понятными словами, без старинных словечек (сей, сию, авось, чую, ныне), без слова «уютный».
            """
            hello = generate_ai_response(hello_prompt, f"новичка зовут {user_name}, поприветствуй, упомяни беседу и расскажи, кто ты и откуда.",
                                         max_sentences=2, max_chars=200, names=(user_name, user_last), min_sentences=2)
            if ai_failed(hello):
                where = f"в беседе «{chat_title}»" if chat_title else "в нашей беседе"
                hello = (f"привет, {user_name}, рада видеть тебя {where}! я гадалка кунегунда, "
                         f"долго жила в пещерах тропикании и вылезла к людям, чтобы помогать магией.")
            hello = fix_gender_words(hello, user_sex)
            screen = get_screen_name(invited_id) if invited_id > 0 else ""
            # у кого нет короткого адреса (id123...), того отмечаем по имени, а не "@id123"
            label = f"@{screen}" if screen and not re.fullmatch(r"id\d+", screen) else None
            hello = tidy_newcomer_text(hello, user_name)
            hello = tag_person(hello, invited_id, (user_name, user_last), label=label)

            # 2) приветственное гадание про жизнь в этой беседе клуба
            scene = pick_fresh("newcomer_scene", NEWCOMER_CHAT_SCENES, keep=12)
            ritual, method = random.choice(NEWCOMER_RITUALS)
            print(f"🎬 [ГАДАНИЕ НОВИЧКУ] {scene}")
            fortune_prompt = SYSTEM_PROMPT_BASE + f"""
            сделай новичку приветственное гадание, как предсказание из шара: что хорошего, а может и смешного, случится с ним в этой беседе вконтакте.
            это беседа клуба по игре аватария: участники вместе играют, общаются, шлют мемы, влюбляются, собираются на клубные события.
            {chat_info}
            сюжет гадания: {scene}.
            предсказание позитивное и конкретное, с маленькой смешной деталью.
            даже простые вещи (найдешь друзей, тебе тут понравится) скажи необычно и смешно, по-своему, как гадалка кунегунда:
            ты гадаешь {method}. упоминай только этот способ гадания, другие (шар, карты, свечи, гущу) не называй.
            не обыгрывай название беседы и не сравнивай новичка с животными. никаких готовых слов вроде «уютная атмосфера».
            пиши простыми, понятными и грамотными предложениями, без старинных словечек (сей, авось, чую, ныне).
            твое настроение сейчас: {tone}. по-доброму, без ворчания и подколов.
            одно-два коротких предложения, всего не больше 25 слов. обращение на ты.
            имя новичка НЕ пиши и не начинай с обращения (родной, дорогой): его уже поприветствовали выше. {who}
            {avoid_repeats_rule(invited_id)}
            """
            fortune = generate_ai_response(fortune_prompt, "сделай новичку приветственное гадание про эту беседу.",
                                           max_sentences=2, max_chars=190, names=(user_name, user_last))
            if ai_failed(fortune):
                fortune = random.choice(NEWCOMER_OFFLINE_FORTUNES)
            fortune = strip_leading_name(fortune, user_name)
            fortune = tidy_newcomer_text(fortune, user_name)
            fortune = fix_gender_words(fortune, user_sex)
            remember_reply(invited_id, fortune)
            reply = f"{hello}\n\n{ritual}\n{fortune}"
            reply += "\n\n" + NEWCOMER_HELP
            send_vk_message(peer_id, reply)
            return

        # Дары Кунегунды
        if handle_gifts_command(peer_id, from_id, msg.get('text', ''), cmid):
            return

        # 2. Пара дня
        if is_love_command(text):
            print("💘 [СОБЫТИЕ] Ищем пару дня!")
            handle_love(peer_id, from_id, cmid)
            return

        # 3. Команда "гадать"
        if is_fortune_command(text):
            print("🔮 [СОБЫТИЕ] Вызвана команда гадать!")
            if not check_and_update_limit_supabase(from_id):
                lname = get_vk_user_full(from_id)[0]
                limit_reply = random.choice(LIMIT_REACHED_RESPONSES)
                if lname:
                    limit_reply = f"{mention(from_id, lname)}, {limit_reply}"
                send_vk_message(peer_id, limit_reply, reply_to_cmid=cmid)
                return

            name, profile_sex, last_name = get_vk_user_full(from_id)
            sex = resolve_sex(name, profile_sex)
            print(f"👤 [ИГРОК] {name or 'имя неизвестно'}, пол: {sex or 'неизвестен'}")
            thinking = random.choice(THINKING_PHRASES).format(name=f"{mention(from_id, name)}, " if name else "")
            placeholder_cmid = send_vk_message(peer_id, thinking, reply_to_cmid=cmid)

            CURRENT_HOT["themes"] = hot_themes()
            if CURRENT_HOT["themes"]:
                print(f"🚫 [ТЕМЫ] пока не трогаем: {', '.join(CURRENT_HOT['themes'])}")
            def one_fortune():
                topic, fact = pick_fact(from_id)
                fact, focus = split_list_fact(fact)
                mood = pick_fresh("mood", FORTUNE_MOODS, keep=4)
                codes = codes_of(from_id)
                bot_rule = ""
                if codes & {"npc_voice", "npc_mask"}:
                    # гадание про мир игрового бота: повар — про кулинарию, диджей — про клуб и музыку...
                    bot = (pick_fresh("voice_bot", VOICE_BOTS, keep=4) if "npc_voice" in codes
                           else day_rng(from_id, "mask").choice(VOICE_BOTS))
                    _gift_ctx.voice_bot = bot
                    topic, fact, focus = bot, NPC_INFO[bot], None
                    if "npc_voice" in codes:
                        bot_rule = (f"\n                в этот раз гадает не кунегунда, а {bot}. это {NPC_INFO[bot]}. "
                                    f"говори его голосом и манерой, но понятно: одно предсказание из его мира в аватарии (то, чем он занимается). без имени бота в начале.")
                    else:
                        bot_rule = (f"\n                ты по рассеянности приняла собеседника за {bot} ({NPC_INFO[bot]}) "
                                    f"и гадаешь ему, как этому боту, про его работу в аватарии. смешно, но понятно.")
                elif random.random() < NPC_SHIP_CHANCE:
                    npc = pick_fresh("npc", without_hot(GAME_NPCS, CURRENT_HOT["themes"]), keep=8)
                    mood = f"шуточный роман (шип) с игровым ботом: {npc_desc(npc)}. по-доброму и смешно, связав это с фактом"
                tone = pick_tone()
                lore = pick_fresh("lore", without_hot(KUNEGUNDA_LORE, CURRENT_HOT["themes"]), keep=20) if KUNEGUNDA_LORE and (random.random() < LORE_CHANCE or "lore" in codes) else None
                gossip = ""
                gossip_name = None
                if "gossip" in codes:
                    others = active_members(peer_id, from_id)
                    if others:
                        o = random.choice(others)
                        gossip_name = (o[1], o[3])
                        gossip = (f"\n            в беседе перо болтливого попугая: добавь в конце одну короткую добрую сплетню про участника беседы {o[1]} "
                                  f"только про хорошее или смешное в игре (например, тайно тренируется на гонках или копит на костюм). "
                                  f"никакой внешности, отношений, оценок и обидного.")
                # одна "изюминка" за раз: либо стиль артефакта, либо формат, либо прием, иначе получается каша
                style_active = bool(codes & set(GIFT_PROMPT_RULES)) or bool(bot_rule)
                fmt = angle = None
                if not style_active:
                    if random.random() < FORMAT_CHANCE:
                        fmt = pick_fresh("format", FORTUNE_FORMATS, keep=6)
                    elif random.random() < ANGLE_CHANCE:
                        angle = pick_fresh("angle", FORTUNE_ANGLES, keep=6)
                print(f"📚 [ФАКТ] {topic}: {fact}" + (f" | главное: {focus}" if focus else ""))
                print(f"🎭 [ТОН] {tone} | о чем: {mood} | подача: {angle} | о себе: {lore or 'нет'} | формат: {fmt or 'обычный'}")

                lore_rule = ""
                max_sent, max_len, max_words = 2, 200, 25
                if codes & {"gossip", "rhyme", "emoji"}:
                    max_sent, max_len, max_words = 3, 260, 32
                if "double" in codes:
                    max_sent, max_len, max_words = 1, 130, 15

                sys_prompt = SYSTEM_PROMPT_BASE + f"""
                предсказание делается про игру аватария, строго про одну тему:
                тема: {topic}
                факт: {fact}

                {("главное в этот раз: " + focus + ". гадай только про это, остальное из списка не упоминай.") if focus else ""}

                как писать предсказание:
                1. только про этот факт. {NO_MIXING_RULE} не придумывай новые предметы.
                2. предскажи {mood}.{(" подай предсказание " + fmt + ".") if fmt else ""}
                2а. НЕ пересказывай факт как справку (получишь столько-то монет, ресурсов, очков), цифры и названия ресурсов не перечисляй.
                    сначала простыми словами скажи, что произойдет, потом одна живая шутка или эмоция. без многоэтажных метафор и лишних деталей.
                    {("прием в этот раз: " + angle + ".") if angle else ""} никаких банальностей вроде тебя ждет удача.
                3. твое настроение сейчас: {tone}. это должно быть сразу заметно.
                4. не больше {max_sent} коротких предложений, всего не больше {max_words} слов.
                5. смысл должен быть понятен с первого прочтения, без нагромождений.
                   из ответа должно быть сразу ясно, что это про игру аватария: назови место, предмет или событие из факта
                   его настоящим игровым названием (например «гонки на серфах», «парк питомцев», «бал темных сил»), не перефразируй до неузнаваемости.
                5а. сегодня {msk_now().strftime("%d.%m.%Y")}. если факт про акцию, праздник или событие, которое уже прошло (ярмарка, хэллоуин, день семьи, пятница 13, весенний пруд, золотая осень и т.п.), гадай про следующее такое же событие: например после 10-й ярмарки будет 11-я, после прошлого хэллоуина будет следующий. предположи, что там будет похожее, как опытная гадалка.
                5б. это предсказание о будущем: не утверждай, что игрок уже что-то сделал. преувеличивать и фантазировать вокруг факта можно, но не тащи предметы из других тем игры и случайные вещи (салаты, отвертки и т.п.).
                6. обращайся на ты. {person_rule(name, sex, last_name)}{lore_rule}{gift_prompt_rule(from_id)}{bot_rule}{gossip}
                {avoid_repeats_rule(from_id)}
                """
                usr_prompt = "погадай мне."
                reply = generate_ai_response(sys_prompt, usr_prompt, max_sentences=max_sent, max_chars=max_len, names=(name, last_name))
                reply = fix_gender_words(reply, sex)
                remember_reply(from_id, reply)
                return reply, lore, gossip_name

            codes = codes_of(from_id)
            reply, lore, gossip_name = one_fortune()
            if ai_failed(reply):
                # нейросети не ответили (лимиты кончились): гадание не тратим
                refund_limit(from_id)
                down = random.choice(AI_DOWN_FORTUNE).format(name=f"{mention(from_id, name)}, " if name else "")
                print("⚠️ [ГАДАНИЕ] Нейросети не ответили, гадание вернула")
                if not (placeholder_cmid and edit_vk_message(peer_id, placeholder_cmid, down)):
                    send_vk_message(peer_id, down, reply_to_cmid=cmid)
                return
            if "double" in codes:
                reply2, _l, _g = one_fortune()
                if not ai_failed(reply2):
                    reply2 = strip_leading_name(reply2, name)
                    reply = f"{reply}\n\n⏳ и второе предсказание: {reply2}"
            reply = tag_person(reply, from_id, (name, last_name))
            reply = apply_gift_extras(reply, codes, peer_id, from_id, sex, gossip_name)
            if lore:
                about_me = lore_phrase(lore)
                if about_me:
                    reply += "\n\n" + about_me
            reply += remaining_note(from_id)
            if not (placeholder_cmid and edit_vk_message(peer_id, placeholder_cmid, reply)):
                send_vk_message(peer_id, reply, reply_to_cmid=cmid)
        else:
            print(f"ℹ️ [ПРОПУСК] Текст '{text}' не является командой гадать")

    except Exception as e:
        print(f"❌ [КРИТИЧЕСКАЯ ОШИБКА В ПОТОКЕ]: {e}")
        traceback.print_exc()
    finally:
        print("-------------------- [ФОНОВЫЙ ПОТОК ЗАВЕРШЕН] --------------------\n")

# --- 6. LONG POLL: бот сам забирает сообщения из ВК ---
# ВК не может подключиться к Render (Can't connect to server),
# поэтому вместо Callback API используем Bots Long Poll API.
# ===================== ДАРЫ КУНЕГУНДЫ =====================
# Раз в 3 дня вечером Кунегунда тянет из колоды артефакт и дарит его случайному
# активному участнику беседы. Артефакт действует 3 дня, пока не придет новый дар.
from gift_cards import card_bytes

GIFT_EVERY_DAYS = 3
GIFT_DURATION_DAYS = 1          # артефакт действует сутки
GIFT_HOURS_MSK = (18, 22)       # вручаем вечером по МСК
GIFT_ACTIVE_DAYS = 3            # выбираем среди тех, кто писал в беседе за эти дни

# key: (название, эффект, текст на карточке, что дает, история)
_DECK = {
 "hourglass_desert": ("Пустынные часы", "extra1", "+1 гадание всем", "у всех +1 гадание в день (4 вместо 3)", "часы, в которых песок течет вверх, потому что время на вашей стороне"),
 "happy_key":        ("Ключ к счастью", "love_extra", "+1 пара дня всем", "у всех пару дня можно искать 2 раза в день", "ключ, который открывает любые двери, кроме моей кладовки"),
 "sand_hourglass":   ("Песочные часы", "double", "Два предсказания в одном", "каждое гадание сразу с двумя предсказаниями", "часы, которые я выиграла в споре у песчаной бури"),
 "dream_crown":      ("Корона мечты", "royal", "Королевские дни", "ко всем в гаданиях я обращаюсь «ваше величество»", "корона, которую мне подарил сон, а я забыла ее вернуть"),
 "crown_shadow":     ("Корона теней", "gothic", "Мрачные дни", "гадания мрачные и драматичные, как в готическом романе, но с хэппи-эндом", "корона, которую теневые жители тропикании прятали под старой пальмой"),
 "crown":            ("Корона беседы", "news", "Срочные новости", "каждое гадание приходит как срочная новость из аватарии", "корона, которую я нашла в сундуке, пока гонялась за сбежавшей ящерицей"),
 "moon_amulet":      ("Лунный амулет", "love_theme", "Гадания о любви", "все гадания про любовь и романтику", "амулет, который светится, когда о тебе кто-то думает перед сном"),
 "prophet_ball":     ("Пророческий шар", "emoji", "Гадания на эмодзи", "каждое гадание начинается с эмодзи-шифра и его разгадки", "шар, который я сама боюсь лишний раз протирать"),
 "curse_scroll":     ("Свиток проклятия", "advice", "Советы Кунегунды", "вместо предсказаний я даю хитрый совет на день в аватарии", "свиток с советами, которые я сто лет собирала в своей пещере"),
 "forget_potion":    ("Зелье забвения", "npc_mask", "Кунегунда все путает", "я все забыла и путаю вас с ботами аватарии: гадаю вам, как диджею или повару", "зелье, после которого я забыла, куда положила свою метлу"),
 "illusion_mask":    ("Маска иллюзий", "npc_voice", "Гадают боты Аватарии", "вместо меня гадания рассказывают боты аватарии: диджей, повар, Пьер и другие", "маска, в которой я могу говорить чужими голосами"),
 "soul_lantern":     ("Фонарь душ", "admirer", "Кто о тебе думает", "в каждом гадании я называю, кто из беседы о тебе думает", "фонарь, который светит прямо в чужие мысли"),
 "star_amulet":      ("Звездный амулет", "horoscope", "Звездный гороскоп", "каждое гадание как гороскоп по звездам аватарии", "амулет из звезды, которая упала прямо в мою чашку чая"),
 "luck_potion":      ("Зелье удачи", "luck_percent", "Процент удачи", "к каждому гаданию я считаю процент удачи на сегодня", "зелье, от которого удача прилипает, как жвачка к подошве"),
 "wish_book":        ("Книга желаний", "word_day", "Слово дня", "к каждому гаданию я открываю книгу и называю твое волшебное слово дня", "книга, в которой на каждой странице только одно слово, но какое"),
 "crystal":          ("Волшебный кристалл", "talisman", "Камень-оберег дня", "к каждому гаданию я подбираю камень-оберег", "кристалл из самой глубокой пещеры, где я жила"),
 "inspire_feather":  ("Перо вдохновения", "rhyme", "Гадания в стихах", "все гадания я рассказываю в рифму", "перо, которым один поэт написал оду моему борщу"),
 "clover":           ("Четырехлистный клевер", "lucky_number", "Счастливое число", "к каждому гаданию я называю счастливое число дня", "клевер, который я сорвала у входа в пещеру в грозовую ночь"),
 "mirror":           ("Зеркало двух судеб", "love_real", "Пара дня — только люди", "пара дня всегда настоящий человек из беседы, без ботов и предметов", "зеркало, в котором отражается тот, кто о тебе думает"),
 "button":           ("Проклятая пуговица", "love_cursed", "Пара дня — бот или предмет", "шуточное проклятие: пара дня всегда бот аватарии, предмет или одиночество", "пуговица с плаща злющего колдуна"),
 "horseshoe":        ("Золотая подкова", "love_match", "Совместимость пары", "к паре дня я добавляю процент совместимости и совместное задание", "подкова, которую потерял конь самого везучего пирата"),
 "ball":             ("Хрустальный шарик", "prophecy", "Пророчество на завтра", "к каждому гаданию бонусное пророчество на завтра", "детеныш моего большого шара, подглядывает в завтра"),
 "cup":              ("Чашка Кунегунды", "lore", "Секреты Кунегунды", "в каждом гадании я выдаю свой секрет", "моя любимая чашка со сколом, из нее я гадала еще бабушке"),
 "feather":          ("Перо болтливого попугая", "gossip", "Сплетни беседы", "в каждом гадании добрая сплетня про кого-то из беседы", "перо попугая, который подслушивал у всех окон тропикании"),
}
ARTIFACTS = {k: {"name": v[0], "code": v[1], "effect": v[3], "story": v[4]} for k, v in _DECK.items()}
GIFT_EXTRA_BY_CODE = {"extra1": 1}
LOVE_PER_DAY_BY_CODE = {"love_extra": 2}
GIFT_RARE_CODES = {"extra1": 0.25, "love_extra": 0.25}   # дополнительные попытки выпадают редко
ADMIN_SCREEN_NAMES = {"sargotmann"}
LOVE_QUESTS = ["вместе прокатиться на гонках на серфах и проиграть друг другу", "сделать совместное фото в фотостудии с самыми глупыми лицами",
               "станцевать в клубе под первую же песню диджея", "покормить питомцев друг друга в парке питомцев",
               "посидеть на качелях у пальмы и молчать ровно минуту", "подарить друг другу самый нелепый подарок из магазина",
               "сыграть бой на подушках, проигравший делает комплимент", "сходить вместе в кафе и заказать одно и то же",
               "обменяться самым смешным стикером в беседе", "вместе пройти мини-игру и не поссориться"]
GIFT_RECENT_WINNERS = 4         # последних счастливчиков стараемся не выбирать снова
GIFT_MIN_MESSAGES = 2           # сколько сообщений за 3 дня нужно, чтобы попасть в розыгрыш
ADMIN_IDS = {691070777} | {int(x) for x in LIMIT_EXEMPT_IDS if x.isdigit()}

GIFT_RULES_TEXT = ("📜 как это работает:\n"
                   "• раз в 3 дня вечером я дарю всей беседе новый артефакт\n"
                   "• он действует для всех сутки, а через 3 дня придет следующий\n"
                   "• «дары» — какой артефакт сейчас, «коллекция» — что у беседы уже было")

# Как пользоваться даром: ничего нового учить не надо, все работает через обычные команды
_FORTUNE_HOW = "пишите «гадать», как обычно"
_LOVE_HOW = "пишите «суженый» или «суженая», как обычно"
GIFT_HOW_TO = {c: _FORTUNE_HOW for c in ("double", "royal", "gothic", "news", "love_theme", "emoji", "advice", "npc_mask",
                                         "npc_voice", "admirer", "horoscope", "luck_percent", "word_day", "talisman",
                                         "rhyme", "lucky_number", "prophecy", "lore", "gossip")}
GIFT_HOW_TO["extra1"] = "пишите «гадать», как обычно, лимит уже увеличен"
GIFT_HOW_TO.update({c: _LOVE_HOW for c in ("love_extra", "love_match", "love_real", "love_cursed")})

_gift_ctx = threading.local()   # в какой беседе сейчас обрабатываем сообщение

def codes_of(user_id=None, peer_id=None):
    """Эффекты артефакта, который сейчас действует в беседе (для всех участников)."""
    peer_id = peer_id or getattr(_gift_ctx, "peer", None)
    if not peer_id:
        return set()
    g = current_gift(peer_id)
    return {ARTIFACTS[g["artifact"]]["code"]} if g and g["artifact"] in ARTIFACTS else set()

_gifts_mem = []        # если таблицы в Supabase нет: [{peer_id, user_id, artifact, given_at, expires_at}]
_activity_mem = {}     # (peer_id, user_id) -> timestamp
_activity_saved = {}   # когда последний раз писали в базу
_love_extra_used = {}  # user_id -> дата второй пары (зеркало)

def _iso(dt):
    return dt.astimezone(timezone.utc).isoformat()

def _parse_dt(v):
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except Exception:
        return None

_msg_counts = {}       # (peer_id, user_id, день) -> сколько сообщений

def _day(ts=None):
    return datetime.fromtimestamp(ts or time.time(), MSK).strftime("%Y-%m-%d")

def note_activity(peer_id, user_id):
    """Считаем сообщения в беседе (для выбора счастливчика)."""
    if not peer_id or peer_id < 2000000000 or not user_id or user_id < 0:
        return
    now = time.time()
    key = (peer_id, user_id, _day(now))
    _msg_counts[key] = _msg_counts.get(key, 0) + 1
    _activity_mem[(peer_id, user_id)] = now
    n = _msg_counts[key]
    if supabase and (n <= GIFT_MIN_MESSAGES or now - _activity_saved.get(key, 0) > 900):
        _activity_saved[key] = now
        try:
            supabase.table("kunegunda_activity").upsert(
                {"peer_id": peer_id, "user_id": user_id, "day": key[2], "msgs": n}).execute()
        except Exception as e:
            print(f"⚠️ [ДАРЫ] Таблица kunegunda_activity недоступна: {e}")

def _load_activity():
    """После перезапуска подтягиваем счетчики за последние дни из базы."""
    if not supabase:
        return
    try:
        since = _day(time.time() - (GIFT_ACTIVE_DAYS + 1) * 86400)
        res = supabase.table("kunegunda_activity").select("*").gte("day", since).execute()
        for r in res.data or []:
            key = (int(r["peer_id"]), int(r["user_id"]), str(r["day"]))
            _msg_counts[key] = max(_msg_counts.get(key, 0), int(r.get("msgs") or 0))
            _activity_mem[(key[0], key[1])] = time.time()
        print(f"🎁 [ДАРЫ] Загружено записей активности: {len(res.data or [])}")
    except Exception as e:
        print(f"⚠️ [ДАРЫ] Не загрузила активность: {e}")

def active_users(peer_id, days=GIFT_ACTIVE_DAYS):
    """Кто написал в беседе хотя бы GIFT_MIN_MESSAGES сообщений за последние days дней."""
    days_set = {_day(time.time() - i * 86400) for i in range(days)}
    totals = {}
    for (p, u, d), n in _msg_counts.items():
        if p == peer_id and d in days_set:
            totals[u] = totals.get(u, 0) + n
    return [u for u, n in totals.items() if n >= GIFT_MIN_MESSAGES]

def known_peers():
    return {p for (p, _u, _d) in _msg_counts}

def gifts_of(peer_id=None, user_id=None):
    rows = []
    if supabase:
        try:
            q = supabase.table("kunegunda_gifts").select("*")
            if peer_id:
                q = q.eq("peer_id", peer_id)
            if user_id:
                q = q.eq("user_id", user_id)
            rows = q.order("given_at", desc=True).execute().data or []
        except Exception as e:
            print(f"⚠️ [ДАРЫ] Таблица kunegunda_gifts недоступна, работаю в памяти: {e}")
            rows = []
    if not rows:
        rows = [g for g in reversed(_gifts_mem)
                if (not peer_id or g["peer_id"] == peer_id) and (not user_id or g["user_id"] == user_id)]
    return rows

def current_gift(peer_id):
    rows = gifts_of(peer_id=peer_id)
    if not rows:
        return None
    exp = _parse_dt(rows[0].get("expires_at"))
    return rows[0] if exp and exp > datetime.now(timezone.utc) else None

def active_artifacts(user_id):
    """Какие дары сейчас действуют у человека (в любой беседе)."""
    now = datetime.now(timezone.utc)
    return [g["artifact"] for g in gifts_of(user_id=user_id)
            if (_parse_dt(g.get("expires_at")) or now) > now]

def end_active_gifts(peer_id):
    """В беседе одновременно действует только один дар: старый заканчивается, когда вручают новый."""
    now = datetime.now(timezone.utc)
    for g in _gifts_mem:
        if g["peer_id"] == peer_id and (_parse_dt(g.get("expires_at")) or now) > now:
            g["expires_at"] = _iso(now)
    if supabase:
        try:
            supabase.table("kunegunda_gifts").update({"expires_at": _iso(now)}) \
                .eq("peer_id", peer_id).gt("expires_at", _iso(now)).execute()
        except Exception as e:
            print(f"⚠️ [ДАРЫ] Не закрыла прошлый дар: {e}")

def save_gift(peer_id, user_id, artifact):
    end_active_gifts(peer_id)
    now = datetime.now(timezone.utc)
    row = {"peer_id": peer_id, "user_id": user_id, "artifact": artifact,
           "given_at": _iso(now), "expires_at": _iso(now + timedelta(days=GIFT_DURATION_DAYS))}
    _gifts_mem.append(row)
    if supabase:
        try:
            supabase.table("kunegunda_gifts").insert(row).execute()
        except Exception as e:
            print(f"⚠️ [ДАРЫ] Не сохранила дар в базу: {e}")

_card_cache = {}   # (peer_id, artifact) -> загруженная картинка, чтобы не грузить заново

def upload_card(peer_id, artifact):
    if (peer_id, artifact) in _card_cache:
        return _card_cache[(peer_id, artifact)]
    a = ARTIFACTS[artifact]
    data = card_bytes(artifact, a["name"], a["effect"])
    for attempt in range(3):
        try:
            server = vk_api_call("photos.getMessagesUploadServer", peer_id=peer_id)
            up = requests.post(server["upload_url"], files={"photo": ("gift.jpg", data, "image/jpeg")}, timeout=60).json()
            if not up.get("photo") or up.get("photo") == "[]":
                raise RuntimeError(f"ВК не принял картинку: {str(up)[:120]}")
            saved = vk_api_call("photos.saveMessagesPhoto", photo=up["photo"], server=up["server"], hash=up["hash"])[0]
            att = f"photo{saved['owner_id']}_{saved['id']}"
            _card_cache[(peer_id, artifact)] = att
            return att
        except Exception as e:
            print(f"⚠️ [ДАРЫ] Картинка дара не загрузилась (попытка {attempt + 1}): {e}")
            time.sleep(2 + attempt * 2)
    return None

def send_with_photo(peer_id, text, attachment=None):
    if not attachment:
        return None
    try:
        vk_api_call("messages.send", peer_ids=peer_id, message=text, attachment=attachment,
                    random_id=random.randint(1, 2**31 - 1))
        print(f"📤 [ДАРЫ] Отправлено с картинкой в {peer_id}")
    except Exception as e:
        print(f"⚠️ [ДАРЫ] Сообщение с картинкой не ушло: {e}")

def pick_gift_winner(peer_id, prev_gifts):
    """Среди активных: сначала те, кто дар еще не получал или получал давно; недавних счастливчиков пропускаем."""
    candidates = active_users(peer_id)
    if not candidates:
        return None
    last_got = {}
    for g in prev_gifts:                       # от новых к старым
        last_got.setdefault(g["user_id"], _parse_dt(g.get("given_at")))
    recent = [g["user_id"] for g in prev_gifts[:GIFT_RECENT_WINNERS]]
    fresh = [u for u in candidates if u not in recent]
    if fresh:
        never = [u for u in fresh if u not in last_got]
        return random.choice(never or fresh)
    # все активные недавно получали: берем того, кто получал давнее всех
    return min(candidates, key=lambda u: last_got.get(u) or datetime.min.replace(tzinfo=timezone.utc))

def give_gift(peer_id, forced_user=None, retry=0, intro=False):
    """Церемония дара для всей беседы."""
    prev = gifts_of(peer_id=peer_id)
    # Колода: артефакт не повторяется, пока не выпадут все остальные
    used = set()
    for g in reversed(prev):                             # от старых к новым
        if g["artifact"] in ARTIFACTS:
            used.add(g["artifact"])
            if len(used) == len(ARTIFACTS):
                used = set()                             # колода закончилась, начинаем новый круг
    pool = [k for k in ARTIFACTS if k not in used] or list(ARTIFACTS)
    artifact = random.choices(pool, weights=[GIFT_RARE_CODES.get(ARTIFACTS[k]["code"], 1.0) for k in pool])[0]
    a = ARTIFACTS[artifact]
    tone = pick_tone(friendly_only=True)
    story = generate_ai_response(SYSTEM_PROMPT_BASE + f"""
        ты раз в три дня даришь всей беседе клуба по аватарии волшебный артефакт.
        сегодня это {a['name']}. его история: {a['story']}. его сила: {a['effect']}.
        расскажи коротко, 1-2 предложения, не больше 30 слов: маленькую легенду этого артефакта и почему он сам пришел именно в эту беседу.
        причина должна быть связана с его силой и подходить всей беседе (например: часы пришли, потому что вам вечно не хватает гаданий; амулет засветился от вашей романтики).
        можно с легкой улыбкой, но без глупостей и без того, что к беседе не относится. настроение: {tone}.
        не перечисляй механику и цифры, название не повторяй, обращайся ко всем на вы.
        """, "расскажи легенду артефакта.", max_sentences=2, max_chars=240)
    if ai_failed(story):
        story = a["story"][:1].upper() + a["story"][1:] + ". теперь он ваш на сутки."
    photo = upload_card(peer_id, artifact)
    if not photo:
        # без картинки дар не отправляем: попробуем позже
        print(f"⚠️ [ДАРЫ] Картинка не загрузилась, дар в беседу {peer_id} пока не отправляю")
        if retry < 3:
            threading.Timer(120, give_gift, args=(peer_id,), kwargs={"retry": retry + 1, "intro": intro}).start()
        return False
    if intro:
        send_vk_message(peer_id, GIFT_INTRO_TEXT)
        time.sleep(4)
    save_gift(peer_id, 0, artifact)
    text = (f"🎁✨ ДАР КУНЕГУНДЫ ДЛЯ ВСЕЙ БЕСЕДЫ ✨🎁\n\n"
            f"на сутки вам достается {a['name']}!\n"
            f"🔮 {story}\n\n"
            f"✨ что это значит: {a['effect']}\n"
            f"👉 {GIFT_HOW_TO[a['code']]}\n\n"
            f"{GIFT_RULES_TEXT}")
    print(f"🎁 [ДАРЫ] Беседа {peer_id} получает {artifact}")
    send_with_photo(peer_id, text, photo)
    return True

GIFT_LAUNCH_DATE = "2026-11-28"   # первая настоящая раздача вечером этого дня
GIFT_INTRO_TEXT = ("✨ у меня появилась новая способность!\n\n"
                   "раз в 3 дня вечером я буду дарить всей беседе волшебный артефакт. "
                   "целые сутки он меняет мои гадания и пары дня для всех: то стихи, то сплетни, то королевские почести. "
                   "какой выпадет, решает судьба.\n\n"
                   "первый дар — прямо сейчас 👀")

def gift_loop():
    """Раз в 15 минут смотрим, не пора ли вручить дар."""
    time.sleep(60)
    while True:
        try:
            hour = msk_now().hour
            if msk_now().strftime("%Y-%m-%d") >= GIFT_LAUNCH_DATE and GIFT_HOURS_MSK[0] <= hour < GIFT_HOURS_MSK[1]:
                for peer in known_peers():
                    last = gifts_of(peer_id=peer)
                    last_dt = _parse_dt(last[0]["given_at"]) if last else None
                    if not last_dt or datetime.now(timezone.utc) - last_dt >= timedelta(days=GIFT_EVERY_DAYS) - timedelta(hours=2):
                        if len(active_users(peer)) >= 2:
                            give_gift(peer, intro=not last)
        except Exception as e:
            print(f"⚠️ [ДАРЫ] Ошибка в цикле даров: {e}")
        time.sleep(900)

GIFTS_WORDS = ("дары", "дар", "!дары", "!дар", "артефакт", "артефакты")
MY_GIFTS_WORDS = ("коллекция", "!коллекция", "мои дары", "коллекция даров", "коллекция беседы")

def is_admin(user_id):
    return user_id in ADMIN_IDS or (user_id and user_id > 0 and get_screen_name(user_id).lower() in ADMIN_SCREEN_NAMES)

def handle_gifts_command(peer_id, from_id, text, cmid):
    """True, если сообщение было командой про дары."""
    t = text.strip().lower()
    if t in MY_GIFTS_WORDS:
        rows = gifts_of(peer_id=peer_id)
        if not rows:
            send_vk_message(peer_id, "🎁 у беседы пока не было даров. шар уже присматривается к вам 👀", reply_to_cmid=cmid)
            return True
        counts = {}
        for r in rows:
            counts[r["artifact"]] = counts.get(r["artifact"], 0) + 1
        lines = [f"🔮 {ARTIFACTS[k]['name']}" + (f" ×{c}" if c > 1 else "") for k, c in counts.items() if k in ARTIFACTS]
        send_vk_message(peer_id, f"🎁 коллекция беседы ({len(lines)} из {len(ARTIFACTS)}):\n" + "\n".join(lines), reply_to_cmid=cmid)
        return True
    if t in GIFTS_WORDS:
        g = current_gift(peer_id)
        if not g:
            rows = gifts_of(peer_id=peer_id)
            nxt = ""
            if rows and _parse_dt(rows[0].get("given_at")):
                days_left = (_parse_dt(rows[0]["given_at"]) + timedelta(days=GIFT_EVERY_DAYS) - datetime.now(timezone.utc)).days + 1
                nxt = f" следующий придет через {max(days_left, 1)} дн. вечером." if days_left > 0 else " следующий придет сегодня вечером."
            send_vk_message(peer_id, "🎁 сейчас артефакта нет." + nxt + "\n\n" + GIFT_RULES_TEXT, reply_to_cmid=cmid)
            return True
        a = ARTIFACTS.get(g["artifact"], {})
        left = _parse_dt(g["expires_at"]) - datetime.now(timezone.utc)
        hours = max(1, int(left.total_seconds() // 3600))
        when = f"{hours // 24} дн. {hours % 24} ч." if hours >= 24 else f"{hours} ч."
        send_vk_message(peer_id,
            f"🎁 сейчас у беседы: {a.get('name')}\n"
            f"✨ {a.get('effect')}\n👉 {GIFT_HOW_TO.get(a.get('code'), '')}\n⏳ действует еще {when}\n\n{GIFT_RULES_TEXT}", reply_to_cmid=cmid)
        return True
    if t.startswith("!вручить дар") and is_admin(from_id):
        give_gift(peer_id)
        return True
    if t.startswith("!запустить дары") and is_admin(from_id):
        give_gift(peer_id, intro=True)
        return True
    return False

GIFT_PROMPT_RULES = {
    "gothic": "в беседе мрачные дни: начни одной мрачной таинственной фразой, а закончи светлым хэппи-эндом. легко и с улыбкой, не страшно.",
    "news": "подай предсказание как короткую срочную новость из аватарии, начни со слова «молния:». весело, как живой ведущий, без канцелярских слов.",
    "love_theme": "в беседе лунные дни: гадание про любовь в аватарии, в этот раз про {love_topic}.",
    "emoji": "начни ответ с 3-4 эмодзи, которые прямо изображают предметы из предсказания, а потом сразу само предсказание (не перечисляй эмодзи словами). только предметы из аватарии.",
    "advice": "вместо предсказания дай один хитрый и полезный совет на сегодня в аватарии про этот факт, с легкой шуткой. начни со слов «мой совет:».",
    "horoscope": "подай предсказание как гороскоп: созвездие назови по предмету из факта (например «созвездие Телескопа»), и в одной фразе скажи, что оно сулит.",
    "rhyme": "напиши предсказание двумя короткими строчками в рифму. простые слова, смысл важнее рифмы.",
}
LOVE_TOPICS = ["свадьбу и кольца", "тайную симпатию", "свидание в кафе", "подарок от поклонника", "совместное фото",
               "танец в клубе", "записку от кого-то", "прогулку в парке", "поцелуй в игре", "ревность и примирение"]
WORDS_OF_DAY = ["ПИРОЖОК", "КОМЕТА", "ТАНЕЦ", "СЕРЕБРО", "ПОДУШКА", "ЖАБУЛЬКА", "КАЧЕЛИ", "ФОТО", "СУНДУК",
                "ЛЕМУР", "КОРОНА", "ВАЛЕНТИНКА", "СЕРФ", "ДИДЖЕЙ", "КОМПЛИМЕНТ", "ЗОЛОТО", "СНЕЖОК", "ПИТОМЕЦ",
                "ТЕЛЕСКОП", "КЛУБ", "СТИКЕР", "ПОДАРОК", "МУЗЫКА", "КАКТУС", "ПАЛЬМА", "БАТИСКАФ"]

LUCKY_STONES = [("аметист", "бережет от лагов и вылетов"), ("янтарь", "притягивает золотые монеты"),
                ("лунный камень", "помогает в любви"), ("изумруд", "к удаче в мини-играх"),
                ("рубин", "дает смелость написать первым"), ("сапфир", "к спокойствию в спорах"),
                ("опал", "к неожиданным подаркам"), ("гранат", "к новым друзьям в клубе"),
                ("бирюза", "бережет от проклятых пуговиц"), ("жемчуг", "к удачным фото")]
PROPHECY_FALLBACK = ["а завтра кто-то в беседе вспомнит о тебе с улыбкой.", "а завтра в аватарии тебе повезет больше обычного.",
                     "а завтра лучше не спорить с диджеем.", "а завтра тебя ждет маленький, но приятный сюрприз."]
DECREE_FALLBACK = ["всем сегодня ставить реакции на сообщения монарха", "кто напишет «скучно», тот танцует в клубе первым",
                   "каждый пусть сделает комплимент соседу по беседе", "запрещено грустить до полуночи по МСК"]
EMOJI_POOL = "🔮🍀🌙⭐️💎🎁🦜🌶️👑🎲🃏🕯☕️🌈🔥💘"

def active_members(peer_id, exclude_id):
    """Участники беседы, которые недавно писали (их знают), иначе все участники."""
    if not peer_id or peer_id < 2000000000:
        return []
    members = [m for m in get_chat_members(peer_id) if m[0] != exclude_id]
    active = set(active_users(peer_id, days=GIFT_ACTIVE_DAYS))
    recent = {u for (p, u, d), n in _msg_counts.items() if p == peer_id and n >= 1}
    return [m for m in members if m[0] in (active or recent)] or members

def day_rng(*key):
    """Случайность, которая одинакова весь день для одного и того же (человек, артефакт)."""
    return random.Random("|".join(str(k) for k in key) + "|" + msk_now().strftime("%Y-%m-%d"))

_prophecy_cache = {}   # (user_id, день) -> пророчество на завтра (одно на весь день)

def day_prophecy(user_id):
    key = (user_id, msk_now().strftime("%Y-%m-%d"))
    if key not in _prophecy_cache:
        text = generate_ai_response(SYSTEM_PROMPT_BASE + """
            придумай одно короткое пророчество на завтра для игрока аватарии, до 15 слов, про игру (место, событие, мини-игру).
            начни словами «а завтра». понятно и с легкой улыбкой, без обращения по имени.""", "пророчество на завтра",
            max_sentences=1, max_chars=140)
        if not text or "завтра" not in text.lower():
            text = day_rng(user_id, "prophecy").choice(PROPHECY_FALLBACK)
        _prophecy_cache[key] = text
    return _prophecy_cache[key]

def apply_gift_extras(reply, codes, peer_id, from_id, sex, gossip_name=None):
    """То, что дар гарантирует сам бот (не надеясь на нейросеть)."""
    if "royal" in codes:
        reply = "👑 ваше величество, " + reply
    if "npc_mask" in codes:
        bot = day_rng(from_id, "mask").choice(VOICE_BOTS)
        reply = f"🧪 (зелье забвения: сегодня я путаю тебя с ботом «{bot}»)\n" + reply
    if "npc_voice" in codes and getattr(_gift_ctx, "voice_bot", None):
        reply = f"🎭 сегодня гадает {_gift_ctx.voice_bot}:\n" + reply
    if "emoji" in codes:
        body = re.sub(r"^\[id\d+\|[^\]]*\],?\s*", "", reply.strip())
        if not body or ord(body[0]) < 0x2190:      # нейросеть не начала с эмодзи: добавляем шифр сами
            reply = "".join(random.sample(EMOJI_POOL, 4)) + " " + reply
    if "prophecy" in codes:
        reply += "\n🔮 пророчество на завтра (одно на весь день): " + day_prophecy(from_id)
    if "gossip" in codes and gossip_name and gossip_name[0].lower()[:3] not in reply.lower():
        verb = "задумала" if gossip_name[1] == "f" else "задумал"
        reply += f"\n🦜 попугай шепчет, что {gossip_name[0]} сегодня что-то {verb} в аватарии..."
    if "word_day" in codes:
        word = day_rng(from_id, "word").choice(WORDS_OF_DAY)
        reply += f"\n📖 твое слово дня: {word}. если сегодня услышишь или увидишь его в аватарии, это знак удачи"
    if "luck_percent" in codes:
        reply += f"\n🧪 твой процент удачи на сегодня: {day_rng(from_id, 'luck').randint(60, 100)}%"
    if "lucky_number" in codes:
        reply += f"\n🍀 твое счастливое число на сегодня: {day_rng(from_id, 'number').randint(1, 99)}"
    if "talisman" in codes:
        stone, why = day_rng(from_id, "stone").choice(LUCKY_STONES)
        reply += f"\n💎 камень-оберег дня: {stone}, {why}"
    if "admirer" in codes:
        others = active_members(peer_id, from_id)
        if others:
            others.sort(key=lambda m: m[0])
            reply += f"\n💌 фонарь душ показывает, что сегодня о тебе думает {day_rng(from_id, 'admirer').choice(others)[1]}"
    if False:
        decree = generate_ai_response(SYSTEM_PROMPT_BASE + """
            придумай один короткий смешной королевский указ для всей беседы клуба по аватарии от имени игрока с короной.
            одно предложение, до 15 слов, без обращения по имени, начни с глагола.""", "указ дня", max_sentences=1, max_chars=140)
        reply += "\n📜 королевский указ дня: " + (decree or random.choice(DECREE_FALLBACK))
    return reply

def gift_prompt_rule(user_id):
    """Добавка в промпт гадания, если в беседе действует артефакт."""
    rules = [GIFT_PROMPT_RULES[c].replace("{love_topic}", random.choice(LOVE_TOPICS))
             for c in codes_of(user_id) if c in GIFT_PROMPT_RULES]
    if not rules:
        return ""
    return ("\n            сегодня в беседе действует артефакт: " + " ".join(rules) +
            "\n            это меняет только форму. смысл тот же: короткое понятное предсказание про факт выше из аватарии.")

def vk_api_call(method, **params):
    params.update({"access_token": VK_GROUP_TOKEN, "v": VK_API_VERSION})
    res = requests.post(f"https://api.vk.com/method/{method}", data=params, timeout=30).json()
    if "error" in res:
        raise RuntimeError(f"{method}: код {res['error'].get('error_code')}: {res['error'].get('error_msg')}")
    return res["response"]

def long_poll_loop():
    if not VK_GROUP_TOKEN:
        print("❌ [LONG POLL] VK_GROUP_TOKEN не задан, Long Poll не запущен.")
        return
    server = None
    while True:
        try:
            if server is None:
                server = vk_api_call("groups.getLongPollServer", group_id=VK_GROUP_ID)
                print("✅ [LONG POLL] Подключилась к ВК, жду сообщений...")
            r = requests.get(server["server"], params={
                "act": "a_check", "key": server["key"], "ts": server["ts"], "wait": 25
            }, timeout=40).json()

            if "failed" in r:
                if r["failed"] == 1:
                    server["ts"] = r["ts"]
                else:
                    print(f"🔄 [LONG POLL] Переподключение (failed={r['failed']})")
                    server = None
                continue

            server["ts"] = r["ts"]
            for update in r.get("updates", []):
                if update.get("type") == "message_new":
                    obj = update.get("object", {})
                    msg = obj.get("message", obj)
                    key = (msg.get("peer_id"), msg.get("conversation_message_id"), msg.get("id"))
                    if key in processed_msg_ids:
                        continue
                    processed_msg_ids.add(key)
                    if len(processed_msg_ids) > 1000:
                        processed_msg_ids.clear()
                    threading.Thread(target=process_event_async, args=(update,), daemon=True).start()
        except Exception as e:
            print(f"❌ [LONG POLL ОШИБКА]: {e}")
            if "код 15" in str(e) or "код 100" in str(e):
                print("ℹ️ Включите Long Poll API: Управление → Работа с API → Long Poll API.")
            server = None
            time.sleep(10)

def keep_awake_loop():
    """Бесплатный Render засыпает без входящих запросов, поэтому раз в 10 минут стучимся сами к себе."""
    while True:
        time.sleep(600)
        try:
            requests.get(SELF_URL, timeout=30)
        except Exception as e:
            print(f"⚠️ [KEEP AWAKE]: {e}")

_started = False
def start_background():
    global _started
    if _started:
        return
    _started = True
    threading.Thread(target=long_poll_loop, daemon=True).start()
    threading.Thread(target=keep_awake_loop, daemon=True).start()
    threading.Thread(target=_load_activity, daemon=True).start()
    threading.Thread(target=gift_loop, daemon=True).start()

start_background()

# --- ХАМУЛЬКА живет в этом же сервисе (адрес /hamulka), чтобы хватало бесплатных часов Render ---
try:
    from hamulka import bot as hamulka_bot
    print("🌶️ [ХАМУЛЬКА] Загружена в общий сервис")
except Exception as e:
    hamulka_bot = None
    print(f"❌ [ХАМУЛЬКА] Не загрузилась: {e}")
    traceback.print_exc()

@app.route('/hamulka', methods=['GET', 'POST'])
def hamulka_callback():
    if not hamulka_bot:
        return 'hamulka not loaded', 500
    return hamulka_bot.bot()

# --- 7. FLASK (страница проверки и запасной Callback API) ---
@app.route('/', methods=['GET', 'POST'])
def vk_callback():
    if request.method == 'GET':
        return 'Bot is running alive!', 200

    data = request.get_json(force=True, silent=True)
    print(f"\n📥 [ВХОДЯЩИЙ ЗАПРОС ОТ ВК]: {data}")

    if not data:
        print("⚠️ [ВХОДЯЩИЙ HTTP] Данные пустые!")
        return 'ok'

    # Проверяем секретный ключ из ВК
    secret = data.get('secret')
    if VK_SECRET_KEY and secret and secret != VK_SECRET_KEY:
        print(f"⚠️ [БЕЗОПАСНОСТЬ] Неверный secret key: {secret}")
        return 'ok'

    type_event = data.get('type')

    if type_event == 'confirmation':
        if not VK_CONFIRMATION_TOKEN:
            print("❌ [CONFIRMATION] VK_CONFIRMATION_TOKEN не задан на Render! ВК не сможет подтвердить сервер.")
            return 'error', 500
        print(f"✅ [CONFIRMATION] Отправляем строку подтверждения: {VK_CONFIRMATION_TOKEN}")
        return VK_CONFIRMATION_TOKEN.strip(), 200

    elif type_event == 'message_new':
        obj = data.get('object', {})
        msg = obj.get('message', obj)
        msg_key = (msg.get('peer_id'), msg.get('conversation_message_id'), msg.get('id'))

        if msg_key[1] or msg_key[2]:
            if msg_key in processed_msg_ids:
                print(f"⚠️ [ДУБЛИКАТ] Сообщение {msg_key} уже обрабатывалось, пропуск.")
                return 'ok'
            processed_msg_ids.add(msg_key)
            if len(processed_msg_ids) > 1000:
                processed_msg_ids.clear()

        print("🚀 [ПОТОК] Запускаем обработку события в фоновом режиме...")
        threading.Thread(target=process_event_async, args=(data,)).start()
        return 'ok'

    return 'ok'

if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5000))
    app.run(host='0.0.0.0', port=port)
