import re
import html
import ast
import operator
import random
import threading
import urllib.parse
from datetime import datetime

import requests

# SSL doğrulaması: certifi varsa onu kullan (Android'de sertifika hatasını çözer).
# buildozer.spec -> requirements satırına "certifi" eklemeyi unutma.
try:
    import certifi
    CA_BUNDLE = certifi.where()
except Exception:
    CA_BUNDLE = True

APP_VERSION = '5.3'


# ---------------------------------------------------------------------------
# Türkçe metin yardımcıları
# ---------------------------------------------------------------------------

_TR_FOLD = str.maketrans({
    'ç': 'c', 'ğ': 'g', 'ı': 'i', 'ö': 'o', 'ş': 's', 'ü': 'u',
    'Ç': 'c', 'Ğ': 'g', 'İ': 'i', 'I': 'i', 'Ö': 'o', 'Ş': 's', 'Ü': 'u',
    'â': 'a', 'î': 'i', 'û': 'u',
})


def fold(text):
    """Türkçe karakterleri ASCII'ye indirip küçültür (ç->c, ı->i, İ->i ...).
    Karakter sayısı değişmez. Eşleştirme için kullanılır, gösterim için değil."""
    return text.translate(_TR_FOLD).lower()


def core(token):
    """Kelimeyi eşleştirme için sadeleştirir: "Ankara'da?" -> "ankara"."""
    token = fold(token).split("'")[0].split('’')[0]
    return re.sub(r'[^a-z0-9]', '', token)


def tokenize(text):
    """(orijinal kelimeler, sadeleştirilmiş kelimeler) -- aynı uzunlukta, aynı sırada."""
    raw = text.split()
    return raw, [core(t) for t in raw]


def tr_capitalize(word):
    if not word:
        return word
    first = {'i': 'İ', 'ı': 'I'}.get(word[0], word[0].upper())
    rest = word[1:].replace('I', 'ı').replace('İ', 'i').lower()
    return first + rest


def has_phrase(words, first, second):
    return any(words[i] == first and words[i + 1].startswith(second)
               for i in range(len(words) - 1))


def reply(text, image_url=None):
    return {'text': text, 'image_url': image_url}


def levenshtein_distance(s1, s2):
    if len(s1) < len(s2):
        return levenshtein_distance(s2, s1)
    if len(s2) == 0:
        return len(s1)

    previous_row = range(len(s2) + 1)
    for i, c1 in enumerate(s1):
        current_row = [i + 1]
        for j, c2 in enumerate(s2):
            insertions = previous_row[j + 1] + 1
            deletions = current_row[j] + 1
            substitutions = previous_row[j] + (c1 != c2)
            current_row.append(min(insertions, deletions, substitutions))
        previous_row = current_row

    return previous_row[-1]


def match_fuzzy(word, targets, max_distance=1):
    """Kelime, hedeflerden biriyle eşleşiyor mu?

    - Kısa hedefler (3 harf ve altı) sadece tam eşleşir ("ne", "tl", "kac" ...).
    - 4+ harfli hedefler ekli hallerini de yakalar ("hava" -> "havada", "havasi").
    - 6+ harfli hedeflerde 1 harflik yazım hatası tolere edilir.
    """
    word = core(word)
    if not word:
        return False
    for target in targets:
        t = fold(target)
        if word == t:
            return True
        if len(t) < 4:
            continue
        extra = len(word) - len(t)
        if word.startswith(t) and extra <= 4:
            return True
        if (max_distance and len(t) >= 6 and abs(extra) <= 1
                and levenshtein_distance(word, t) <= 1):
            return True
    return False


# ---------------------------------------------------------------------------
# Anahtar kelime listeleri (hepsi ASCII / "fold" edilmiş biçimde)
# ---------------------------------------------------------------------------

IMAGE_WORDS = ['resim', 'resmi', 'gorsel', 'cizim', 'ciz', 'fotograf']
IMAGE_ACTIONS = ['yap', 'yapar', 'yapsana', 'ciz', 'cizsene', 'cizdir',
                 'olustur', 'uret', 'hazirla', 'tasarla']
IMAGE_FILLERS = {'bana', 'bir', 'lutfen'}
STYLE_HINTS = ('cartoon', 'anime', 'painting', 'drawing', 'sketch', 'illustration',
               'pixel', 'watercolor', 'watercolour', '3d', 'vector', 'comic', 'minimal')

TIME_ANCHORS = {'saat', 'saati', 'saatini', 'tarih', 'tarihi', 'tarihini',
                'bugun', 'bugunun', 'gunlerden', 'gun', 'gundeyiz', 'ayin'}
TIME_FILLERS = {'kac', 'kaci', 'kactir', 'kacta', 'ne', 'nedir', 'su', 'an', 'simdi',
                'suan', 'bana', 'soyle', 'soyler', 'misin', 'acaba', 'bugunku',
                'hangi', 'bu', 'ver', 'mi', 'mu', 'lutfen'}
TIME_ALLOWED = TIME_ANCHORS | TIME_FILLERS

FINANCE_ASSETS = ['dolar', 'euro', 'eur', 'btc', 'bitcoin', 'doviz']
FINANCE_QUERIES = ['kac', 'kaci', 'kactir', 'kuru', 'kur', 'fiyati', 'fiyat',
                   'tl', 'kadar', 'ederi']

WEATHER_STRONG = ['derece', 'yagmur', 'yagacak', 'sicaklik', 'ruzgar']
WEATHER_SUPPORT = ['durumu', 'durum', 'nasil', 'kac', 'derece', 'bugun', 'yarin',
                   'sicak', 'soguk', 'simdi', 'tahmini', 'raporu']
WEATHER_IGNORE = {'mi', 'mu', 'ne', 'kadar', 'suan', 'su', 'an', 'acaba', 'var', 'yok',
                  'bana', 'soyle', 'lutfen', 'hakkinda', 'icin', 'nedir', 'olacak',
                  'nasildir', 'yagiyor', 'yagacak'}

GREETING_WORDS = {'merhaba', 'merhabalar', 'selam', 'selamun', 'aleykum', 'gunaydin',
                  'naber', 'yardim', 'salam', 'yapabilirsin'}
GREETING_FILLERS = GREETING_WORDS | {'bot', 'ya', 'abi', 'dostum', 'canim', 'iyi',
                                     'aksamlar', 'geceler', 'gunler', 'neler', 'sen', 'bana'}

WIKI_STOP_WORDS = {'nedir', 'kimdir', 'nerede', 'nerededir', 'neresi', 'neresidir',
                   'demek', 'hakkinda', 'bilgi', 'verir', 'verirmisin', 'misin',
                   'anlami', 'ne', 'zaman', 'lutfen', 'bana', 'anlat', 'anlatir', 'kim'}

LANGUAGES = {
    'turkce': 'tr', 'ingilizce': 'en', 'almanca': 'de', 'fransizca': 'fr',
    'ispanyolca': 'es', 'rusca': 'ru', 'arapca': 'ar', 'italyanca': 'it',
    'japonca': 'ja', 'korece': 'ko', 'portekizce': 'pt',
}


def lang_of(word):
    """Kelime bir dil adıysa (ingilizce, ingilizceye, ingilizcesi ...) kodunu döndürür."""
    for name, code in LANGUAGES.items():
        if word.startswith(name) and len(word) - len(name) <= 4:
            return code
    return None


def is_drawing_request(words):
    has_word = any(match_fuzzy(w, IMAGE_WORDS) for w in words)
    has_action = any(match_fuzzy(w, IMAGE_ACTIONS) for w in words)
    return has_word and has_action


# ---------------------------------------------------------------------------
# Hesap makinesi
# ---------------------------------------------------------------------------

class SafeCalculator:
    SAFE_OPERATORS = {
        ast.Add: operator.add, ast.Sub: operator.sub,
        ast.Mult: operator.mul, ast.Div: operator.truediv,
        ast.USub: operator.neg, ast.UAdd: operator.pos,
    }
    MATH_WORDS = ['carpi', 'bolu', 'arti', 'eksi', 'yuzde']
    MATH_FILLERS = ['kac', 'kaci', 'eder', 'kactir', 'nedir', 'hesapla', 'sonuc',
                    'sonucu', 'yapar', 'bul', 'hesap', 'lutfen', 'bana', 'esittir']

    @classmethod
    def eval_node(cls, node):
        if isinstance(node, ast.Constant):
            if isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
                return node.value
            raise TypeError('Geçersiz sayı')
        if isinstance(node, ast.BinOp):
            return cls.SAFE_OPERATORS[type(node.op)](cls.eval_node(node.left), cls.eval_node(node.right))
        if isinstance(node, ast.UnaryOp):
            return cls.SAFE_OPERATORS[type(node.op)](cls.eval_node(node.operand))
        raise TypeError('Bilinmeyen İşlem')

    @staticmethod
    def fmt(n):
        if isinstance(n, float):
            if n.is_integer():
                return str(int(n))
            return format(round(n, 10), 'f').rstrip('0').rstrip('.')
        return str(n)

    @classmethod
    def looks_like_math(cls, text):
        """Mesajın TAMAMI bir hesap gibi mi görünüyor? (tarih, "1881-1938 arası" gibi
        cümleleri hesap sanmamak için kalan kelimelere de bakılır.)"""
        f = fold(text)
        if re.search(r'\b\d{4}-\d{1,2}-\d{1,2}\b|\b\d{1,2}[./]\d{1,2}[./]\d{4}\b', f):
            return False
        has_op = bool(re.search(r'\d\s*[x*+\-/]\s*\d', f)) or '%' in f
        stripped = re.sub(r"['’][a-z]*", ' ', f)
        words = [w for w in re.findall(r'[a-z]+', stripped) if len(w) > 2]
        has_word = any(match_fuzzy(w, cls.MATH_WORDS) for w in words)
        if not (has_op or has_word):
            return False
        allowed = cls.MATH_WORDS + cls.MATH_FILLERS
        return all(match_fuzzy(w, allowed) for w in words)

    @classmethod
    def calculate(cls, expr):
        f = fold(expr).strip()

        # "200'ün yüzde 15'i", "200 % 15" gibi yüzde hesapları
        pct = re.search(
            r"(\d+(?:[.,]\d+)?)\s*(?:['’][a-z]+)?\s*(?:yuzde|%)\s*(\d+(?:[.,]\d+)?)", f)
        if pct:
            val = float(pct.group(1).replace(',', '.'))
            rate = float(pct.group(2).replace(',', '.'))
            res = val * rate / 100
            return (f"Hesaplama Sonucu:\n{cls.fmt(val)} sayısının %{cls.fmt(rate)}'i = "
                    f"{cls.fmt(res)}\n\n[Kaynak: Matematik Motoru]")

        f = re.sub(r'(?<=\d)\s*x\s*(?=\d)', '*', f)
        for wrong, correct in (('carpi', '*'), ('bolu', '/'), ('arti', '+'), ('eksi', '-')):
            f = f.replace(wrong, correct)

        f = re.sub(r'[^0-9+\-*/(). ,]', '', f).replace(',', '.').strip()
        if not f:
            return None

        try:
            result = cls.eval_node(ast.parse(f, mode='eval').body)
        except ZeroDivisionError:
            return "Hesaplama Sonucu:\nSıfıra bölme yapılamaz.\n\n[Kaynak: Matematik Motoru]"
        except Exception:
            return None
        return f"Hesaplama Sonucu:\n{cls.fmt(result)}\n\n[Kaynak: Matematik Motoru]"


# ---------------------------------------------------------------------------
# Bot mantığı
# ---------------------------------------------------------------------------

class SalamBotLogic:
    def __init__(self):
        self.default_city = 'Ankara'
        self.ua = 'Mozilla/5.0 (Linux; Android 10) AppleWebKit/537.36'

    # -- ağ ------------------------------------------------------------------

    def _request(self, url, params=None, post_data=None, timeout=8):
        headers = {'User-Agent': self.ua}
        try:
            if post_data is not None:
                r = requests.post(url, json=post_data, headers=headers,
                                  timeout=timeout, verify=CA_BUNDLE)
            else:
                r = requests.get(url, params=params, headers=headers,
                                 timeout=timeout, verify=CA_BUNDLE)
            return r if r.status_code == 200 else None
        except Exception:
            return None

    def fetch_json(self, url, params=None, post_data=None, timeout=8):
        r = self._request(url, params, post_data, timeout)
        if r is None:
            return None
        try:
            return r.json()
        except ValueError:
            return None

    def fetch_text(self, url, params=None, post_data=None, timeout=8):
        r = self._request(url, params, post_data, timeout)
        return r.text if r is not None else None

    # -- yardımcı servisler ---------------------------------------------------

    def translate_text(self, text, target_lang='tr'):
        res = self.fetch_json(
            'https://translate.googleapis.com/translate_a/single',
            params={'client': 'gtx', 'sl': 'auto', 'tl': target_lang, 'dt': 't', 'q': text},
        )
        try:
            if isinstance(res, list) and res and res[0]:
                return ''.join(part[0] for part in res[0] if part and part[0])
        except Exception:
            pass
        return None

    def generate_image(self, prompt):
        raw, cores = tokenize(prompt)
        kept = [r for r, c in zip(raw, cores)
                if c not in IMAGE_FILLERS
                and not match_fuzzy(c, IMAGE_WORDS + IMAGE_ACTIONS)]
        clean_prompt = ' '.join(kept).strip() or prompt

        english_prompt = self.translate_text(clean_prompt, target_lang='en') or clean_prompt
        if any(hint in english_prompt.lower() for hint in STYLE_HINTS):
            style = 'highly detailed'
        else:
            style = 'highly detailed, cinematic lighting, photorealistic'
        encoded_prompt = urllib.parse.quote(f"{english_prompt}, {style}")

        seed = random.randint(1, 99999)
        image_url = (f"https://image.pollinations.ai/prompt/{encoded_prompt}"
                     f"?width=1024&height=1024&model=flux&enhance=true&nologo=true&seed={seed}")
        return reply(f"Görsel isteği: {clean_prompt}", image_url)

    def clean_query(self, query):
        kept = []
        for w in query.split():
            if core(w) in WIKI_STOP_WORDS:
                continue
            w = w.split("'")[0].split('’')[0].strip('?!.,;:"()')
            if w:
                kept.append(w)
        return ' '.join(kept) or query

    @staticmethod
    def _tokens_overlap(a_tokens, b_tokens):
        for a in a_tokens:
            for b in b_tokens:
                if a == b:
                    return True
                if len(a) >= 4 and len(b) >= 4 and (a.startswith(b) or b.startswith(a)):
                    return True
        return False

    def wikipedia_lookup(self, text):
        """Sadece sorguyla alakalı bir madde bulunursa cevap döndürür."""
        cleaned = self.clean_query(text)
        q_tokens = [t for t in (core(w) for w in cleaned.split()) if len(t) > 2]
        if not q_tokens:
            return None

        base = 'https://tr.wikipedia.org/w/api.php'
        data = self.fetch_json(base, {'action': 'query', 'list': 'search',
                                      'srsearch': cleaned, 'srlimit': 3, 'format': 'json'})
        hits = data.get('query', {}).get('search', []) if isinstance(data, dict) else []

        for hit in hits:
            title = hit.get('title', '')
            title_tokens = [t for t in (core(w) for w in title.split()) if len(t) > 2]
            if not self._tokens_overlap(q_tokens, title_tokens):
                continue
            content = self.fetch_json(base, {
                'action': 'query', 'prop': 'extracts', 'explaintext': 1,
                'exintro': 1, 'exchars': 700, 'pageids': hit['pageid'], 'format': 'json',
            })
            if not isinstance(content, dict):
                continue
            pages = (content.get('query') or {}).get('pages') or {}
            page = pages.get(str(hit['pageid'])) or {}
            extract = html.unescape(page.get('extract') or '').strip()
            if extract:
                return reply(f"{page.get('title', title)}\n\n{extract}\n\n[Kaynak: Türkçe Wikipedia]")
        return None

    # -- ana akış -------------------------------------------------------------

    def process(self, text):
        raw, words = tokenize(text)
        low_text = ' '.join(words)
        if not any(words):
            return reply('Bir şey yazmadın gibi görünüyor. Ne öğrenmek istersin?')

        is_dictionary_query = (has_phrase(words, 'ne', 'demek')
                               or ('anlami' in words and 'nedir' in words)
                               or 'sozluk' in words)

        # 0) Selamlaşma / yardım
        if (any(w in GREETING_WORDS for w in words)
                and all((not w) or w in GREETING_FILLERS for w in words)):
            return reply(
                'Merhaba! Ben Salam Bot. Şunlarda yardımcı olabilirim:\n'
                '• Hava durumu ("İstanbul hava durumu")\n'
                '• Döviz ve Bitcoin ("dolar kaç tl")\n'
                '• Çeviri ("merhaba ingilizce çevir")\n'
                '• Hesaplama ("200\'ün yüzde 15\'i")\n'
                '• Resim çizme ("kedi resmi çiz")\n'
                '• Genel bilgi soruları'
            )

        # 1) Resim çizme
        if is_drawing_request(words):
            return self.generate_image(text)

        # 2) Saat / tarih (mesajın tamamı saat/tarih sorusuysa)
        if (any(w in TIME_ANCHORS for w in words)
                and all((not w) or w in TIME_ALLOWED for w in words)):
            now = datetime.now()
            gunler = ['Pazartesi', 'Salı', 'Çarşamba', 'Perşembe', 'Cuma', 'Cumartesi', 'Pazar']
            return reply(f"Tarih: {now.strftime('%d.%m.%Y')} ({gunler[now.weekday()]})\n"
                         f"Saat: {now.strftime('%H:%M')}\n\n[Kaynak: Cihaz Saati]")

        # 3) Çeviri
        trans_cmd = [i for i, w in enumerate(words) if match_fuzzy(w, ['cevir', 'tercume'])]
        lang_idx = {i: lang_of(w) for i, w in enumerate(words) if lang_of(w)}
        is_translation = (
            bool(trans_cmd)
            or has_phrase(words, 'ne', 'demek')
            or any(w.endswith(('cesi', 'casi')) and lang_of(w) for w in words)
        )
        if is_translation:
            target_lang = next(iter(lang_idx.values()), None)

            quoted = re.search(r'["“”«](.+?)["“”»]', text)
            if quoted:
                clean_p = quoted.group(1).strip()
            else:
                drop = set(trans_cmd) | set(lang_idx)
                for i in trans_cmd:
                    j = i + 1
                    while j < len(words) and words[j] in ('et', 'eder', 'edebilir', 'misin', 'musun'):
                        drop.add(j)
                        j += 1
                for i in range(len(words) - 1):
                    if words[i] == 'ne' and words[i + 1].startswith('demek'):
                        drop.update((i, i + 1))
                clean_p = ' '.join(r for i, r in enumerate(raw) if i not in drop)
                clean_p = clean_p.strip(' :,-–')

            if clean_p:
                translated = self.translate_text(clean_p, target_lang=target_lang or 'tr')
                # Dil belirtilmediyse ve metin zaten Türkçeyse İngilizceye çevir
                if translated and not target_lang and fold(translated) == fold(clean_p):
                    translated = self.translate_text(clean_p, target_lang='en') or translated
                if translated:
                    return reply(f"Çeviri Sonucu:\n{translated}\n\n[Kaynak: Çeviri Motoru]")
                return reply('Çeviri servisine şu an ulaşamadım, biraz sonra tekrar dener misin?')

        # 4) Matematik
        if not is_dictionary_query and SafeCalculator.looks_like_math(text):
            calc_res = SafeCalculator.calculate(text)
            if calc_res:
                return reply(calc_res)

        # 5) Döviz / Bitcoin
        if (not is_dictionary_query
                and any(match_fuzzy(w, FINANCE_ASSETS) for w in words)
                and (any(match_fuzzy(w, FINANCE_QUERIES) for w in words) or len(words) <= 2)):
            if any(match_fuzzy(w, ['btc', 'bitcoin']) for w in words):
                btc = self.fetch_json(
                    'https://api.coingecko.com/api/v3/simple/price?ids=bitcoin&vs_currencies=usd,try')
                if isinstance(btc, dict) and 'bitcoin' in btc:
                    return reply(f"Bitcoin (BTC):\n${btc['bitcoin']['usd']:,} / "
                                 f"{btc['bitcoin']['try']:,} TL\n\n[Kaynak: CoinGecko API]")
                return reply('Bitcoin fiyatına şu an ulaşamadım, biraz sonra tekrar dener misin?')

            fin = self.fetch_json('https://api.exchangerate-api.com/v4/latest/USD')
            rates = fin.get('rates') if isinstance(fin, dict) else None
            if rates and rates.get('TRY'):
                try_rate = rates['TRY']
                eur_try = try_rate / rates.get('EUR', 1)
                want_eur = any(match_fuzzy(w, ['euro', 'eur']) for w in words)
                want_usd = any(match_fuzzy(w, ['dolar']) for w in words)
                lines = []
                if want_usd or not want_eur:
                    lines.append(f"1 USD = {try_rate:.2f} TL")
                if want_eur or not want_usd:
                    lines.append(f"1 EUR = {eur_try:.2f} TL")
                title = 'Piyasa Özeti' if len(lines) > 1 else 'Döviz Kuru'
                return reply(f"{title}:\n" + '\n'.join(lines) + "\n\n[Kaynak: ExchangeRate API]")
            return reply('Döviz verisine şu an ulaşamadım, biraz sonra tekrar dener misin?')

        # 6) Hava durumu
        has_hava = any(match_fuzzy(w, ['hava']) for w in words)
        has_strong = any(match_fuzzy(w, WEATHER_STRONG) for w in words)
        has_support = any(match_fuzzy(w, WEATHER_SUPPORT) for w in words)
        if (has_strong or (has_hava and has_support)) and not is_dictionary_query:
            candidates = [(self.default_city.lower(), self.default_city)]
            skip_words = WEATHER_STRONG + WEATHER_SUPPORT + ['hava']
            for r, c in zip(raw, words):
                if len(c) <= 2 or c in WEATHER_IGNORE or match_fuzzy(c, skip_words):
                    continue
                shown = re.sub(r"[^A-Za-zÇĞİÖŞÜçğıöşü]", '', r.split("'")[0].split('’')[0])
                candidates = [(c, tr_capitalize(shown))]
                had_apostrophe = ("'" in r) or ('’' in r)
                if not had_apostrophe and len(c) > 5 and c.endswith(('da', 'de', 'ta', 'te')):
                    candidates.append((c[:-2], tr_capitalize(shown[:-2])))  # "Ankarada" -> "Ankara"
                break

            for query_name, shown_name in candidates:
                data = self.fetch_json(f'https://wttr.in/{urllib.parse.quote(query_name)}',
                                       {'format': 'j1', 'lang': 'tr'})
                if isinstance(data, dict) and data.get('current_condition'):
                    cur = data['current_condition'][0]
                    desc_list = cur.get('lang_tr') or cur.get('weatherDesc') or [{}]
                    desc = desc_list[0].get('value', '-')
                    return reply(f"{shown_name} Hava Durumu:\nSıcaklık: {cur.get('temp_C', '?')}°C\n"
                                 f"Durum: {desc}\nNem: %{cur.get('humidity', '?')}\n\n[Kaynak: wttr.in]")
            # Şehir bulunamadıysa diğer adımlara düş

        # 7) Türkçe Wikipedia (yalnızca sorguyla alakalı madde varsa)
        wiki = self.wikipedia_lookup(text)
        if wiki:
            return wiki

        # 8) Yapay zeka (Pollinations) - son çare
        ai_res = self.fetch_text(
            'https://text.pollinations.ai/',
            post_data={
                'messages': [
                    {'role': 'system', 'content': 'Adın Salam Bot. Türkçe, kısa ve doğrudan yanıtlar ver. Kullanıcı kelimeleri yanlış yazmış olsa bile ne demek istediğini anla ve doğru şekilde yanıtla.'},
                    {'role': 'user', 'content': text},
                ],
                'private': True,
            },
            timeout=25,
        )
        if ai_res and ai_res.strip():
            return reply(f"{ai_res.strip()}\n\n[Kaynak: Salam Bot]")

        return reply('Üzgünüm, bu konuda bir bilgiye ulaşamadım.')
