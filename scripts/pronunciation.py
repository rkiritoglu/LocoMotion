#!/usr/bin/env python3
"""
LocoMotion Multilingual Language Detector & Native Pronunciation Engine

Distinguishes Turkish words/morphology from non-Turkish proper nouns, railway lines,
and regional toponyms across routes, converting foreign terms to their native-language
pronunciation for TTS narration while preserving original spelling in visual cards.
"""

import json
from pathlib import Path
import re
import urllib.parse
import urllib.request


BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_FILE = BASE_DIR / "config.json"

LANGUAGE_LABELS = {
    "tr": "Türkçe",
    "en": "İngilizce / İskoçça",
    "it": "İtalyanca",
    "fr": "Fransızca",
    "es": "İspanyolca",
    "no": "Norveççe",
    "de": "Almanca / İsviçre",
    "ja": "Japonca",
    "af": "Afrikaans",
    "si": "Seylanca / Tamil",
}

# Google Translate TTS language code mapping (af/si map safely if unsupported)
TTS_LANG_MAP = {
    "tr": "tr",
    "en": "en",
    "it": "it",
    "fr": "fr",
    "es": "es",
    "no": "no",
    "de": "de",
    "ja": "ja",
    "af": "nl",
    "si": "en",
}

# Tier 1: Curated Multilingual Railway & Regional Toponym Lexicon
# Keys are matched longest-first, case-insensitively on word/apostrophe boundaries.
# Values are (native_lang_code, turkish_phonetic_reading).
PRONUNCIATION_LEXICON = {
    # Brand & General Railway Terms
    "locomotion": ("en", "Lokomouşın"),
    "railways": ("en", "Reylveyz"),
    "railway": ("en", "Reylvey"),
    "class": ("en", "Klas"),
    "express": ("en", "Ekspres"),
    "eurail pass": ("en", "Yuroreyl Pas"),
    "swiss travel pass": ("en", "Svis Trevıl Pas"),
    "unesco": ("en", "Yunesko"),
    "black five": ("en", "Blek Fayv"),
    "grand suite": ("fr", "Gran Süit"),
    "art deco": ("fr", "Art Deko"),
    "first passage to the west": ("en", "Först Pesıc tu dı Vest"),
    "the big hole": ("en", "Dı Big Hol"),
    "the last spike": ("en", "Dı Last Spayk"),
    "neptune's staircase": ("en", "Neptyunz Steyrkeys"),
    "hell's gate": ("en", "Helz Geyt"),
    "superliner": ("en", "Süpırlaynır"),
    "sightseer lounge": ("en", "Saytsiır Launc"),
    "goldleaf dome": ("en", "Goldlif Dom"),
    "goldleaf": ("en", "Goldlif"),
    "pride of africa": ("en", "Prayd of Afrika"),
    "pullman": ("en", "Pulmın"),
    "genesis": ("en", "Cenesis"),
    "alpine": ("en", "Alpayn"),
    "larch": ("en", "Larç"),
    "foliage": ("fr", "Folyaj"),

    # Scotland — Jacobite Steam Train
    "jacobite": ("en", "Cekıbayt"),
    "the jacobite": ("en", "Dı Cekıbayt"),
    "west highland line": ("en", "Vest Haylınd Layn"),
    "west highland": ("en", "Vest Haylınd"),
    "highland": ("en", "Haylınd"),
    "fort william": ("en", "Fort Vilyım"),
    "ben nevis": ("en", "Ben Nevis"),
    "mallaig": ("en", "Maleg"),
    "banavie": ("en", "Banavi"),
    "glenfinnan": ("en", "Glenfinın"),
    "arisaig": ("en", "Eriseg"),
    "loch shiel": ("en", "Loh Şiil"),
    "loch morar": ("en", "Loh Morar"),
    "loch eil": ("en", "Loh İl"),
    "morar": ("en", "Morar"),
    "silver sands of morar": ("en", "Silvır Sendz of Morar"),
    "finnan": ("en", "Finın"),
    "skye": ("en", "Skay"),
    "caledonian": ("en", "Kaledonyın"),
    "stanier": ("en", "Steniyır"),
    "lner peppercorn": ("en", "Liner Pepırkorn"),
    "peppercorn": ("en", "Pepırkorn"),
    "mark 1": ("en", "Mark Van"),
    "bonnie prince charlie": ("en", "Boni Prins Çarli"),
    "charles edward stuart": ("en", "Çarlz Edvırd Styuart"),
    "concrete bob": ("en", "Konkrit Bob"),
    "robert mcalpine": ("en", "Robırt Mekalpayn"),

    # USA — California Zephyr
    "california zephyr": ("en", "Kaliforniya Zefır"),
    "california": ("en", "Kaliforniya"),
    "zephyr": ("en", "Zefır"),
    "sierra nevada": ("es", "Siyera Nevada"),
    "chicago": ("en", "Şikago"),
    "san francisco": ("en", "San Fransisko"),
    "colorado": ("en", "Kolorado"),
    "ruby": ("en", "Rubi"),
    "moffat": ("en", "Mofıt"),
    "donner": ("en", "Donır"),

    # Canada — Rocky Mountaineer
    "rocky mountaineer": ("en", "Roki Mauntıniır"),
    "british columbia": ("en", "Britiş Kolambiya"),
    "alberta": ("en", "Albörta"),
    "vancouver": ("en", "Venkuvır"),
    "kamloops": ("en", "Kemlups"),
    "fraser": ("en", "Freyzır"),
    "craigellachie": ("en", "Kregelahhi"),
    "continental divide": ("en", "Kontinentıl Divayd"),
    "banff": ("en", "Benf"),
    "okanagan": ("en", "Okanagın"),
    "canadian pacific railway": ("en", "Kanediyın Pasifik Reylvey"),
    "canadian pacific": ("en", "Kanediyın Pasifik"),

    # Switzerland & Italy — Centovalli & Bernina Express & Glacier Express
    "ferrovia vigezzina-centovalli": ("it", "Ferroviya Vicetsina Çentovalli"),
    "vigezzina-centovalli": ("it", "Vicetsina Çentovalli"),
    "centovallina": ("it", "Çentovallina"),
    "centovalli": ("it", "Çentovalli"),
    "vigezzina": ("it", "Vicetsina"),
    "valle vigezzo": ("it", "Valle Vicetso"),
    "santa maria maggiore": ("it", "Santa Mariya Maccore"),
    "madonna del sangue": ("it", "Madonna del Sangve"),
    "piazza del mercato": ("it", "Piyatsa del Merkato"),
    "museo dello spazzacamino": ("it", "Muzeo dello Spatsakamino"),
    "lago maggiore": ("it", "Lago Maccore"),
    "domodossola": ("it", "Domodossola"),
    "locarno": ("it", "Lokarno"),
    "ticino": ("it", "Tiçino"),
    "intragna": ("it", "İntranya"),
    "isorno": ("it", "İzorno"),
    "ruinacci": ("it", "Ruinaççi"),
    "melezzo": ("it", "Meletso"),
    "camedo": ("it", "Kamedo"),
    "toce": ("it", "Toçe"),
    "piyemonte": ("it", "Piyemonte"),
    "bernina express": ("it", "Bernina Ekspres"),
    "ospizio bernina": ("it", "Ospitsyo Bernina"),
    "brusio": ("it", "Bruzyo"),
    "tirano": ("it", "Tirano"),
    "alp grüm": ("de", "Alp Grüm"),
    "landwasser": ("de", "Landvasır"),
    "chur": ("de", "Kur"),
    "albula": ("de", "Albula"),
    "preda": ("de", "Preda"),
    "bergün": ("de", "Bergün"),
    "allegra": ("it", "Allegra"),
    "poschiavo": ("it", "Poskyavo"),
    "st. moritz": ("de", "Sankt Morits"),
    "glacier express": ("en", "Gleyşır Ekspres"),
    "zermatt": ("de", "Zermat"),
    "oberalp": ("de", "Oberalp"),
    "rhine": ("en", "Rayn"),
    "simplon": ("fr", "Semplon"),

    # Orient Express (France / Europe / Turkey)
    "venice simplon-orient-express": ("fr", "Venis Semplon Oryant Ekspres"),
    "orient-express": ("fr", "Oryant Ekspres"),
    "orient express": ("fr", "Oryant Ekspres"),
    "gare de l'est": ("fr", "Gar dö Lest"),
    "compagnie internationale des wagons-lits": ("fr", "Kompani Enternasyonal de Vagon Li"),
    "côte d'azur": ("fr", "Kot Dazür"),
    "rené lalique": ("fr", "Röne Lalik"),
    "lalique": ("fr", "Lalik"),
    "sinaia": ("en", "Sinaya"),
    "peleş": ("en", "Peleş"),
    "paris": ("fr", "Paris"),
    "ciwl": ("fr", "Se İ Ve El"),

    # Norway — Flåm Railway
    "flåmsbana": ("no", "Flomsbana"),
    "flåm": ("no", "Flom"),
    "aurlandsfjord": ("no", "Orlandsfyord"),
    "aurland": ("no", "Orland"),
    "myrdal": ("no", "Mürdal"),
    "kjosfossen": ("no", "Şosfossen"),
    "rallarvegen": ("no", "Rallarvegen"),
    "hareina": ("no", "Hareyna"),
    "huldra": ("no", "Huldra"),

    # Argentina & Peru — Tren a las Nubes / Hiram Bingham
    "tren a las nubes": ("es", "Tren a las Nubes"),
    "san antonio de los cobres": ("es", "San Antonyo de los Kobres"),
    "quebrada del toro": ("es", "Kebrada del Toro"),
    "la polvorilla": ("es", "La Polvoriya"),
    "polvorilla": ("es", "Polvoriya"),
    "chorrillos": ("es", "Çoriyos"),
    "salta": ("es", "Salta"),
    "general motors": ("en", "Cenerıl Motırs"),
    "richard maury": ("en", "Riçırd Mori"),
    "belmond hiram bingham": ("en", "Belmond Hayrım Bingım"),
    "hiram bingham": ("en", "Hayrım Bingım"),
    "machu picchu": ("es", "Maçu Pikçu"),
    "urubamba": ("es", "Urubamba"),
    "aguas calientes": ("es", "Agvas Kalyentes"),
    "cusco": ("es", "Kusko"),

    # Sri Lanka & India
    "kandy": ("en", "Kendi"),
    "ella": ("en", "Ella"),
    "peradeniya": ("si", "Peradeniya"),
    "hatton": ("en", "Hetın"),
    "sri pada": ("si", "Şri Pada"),
    "nanu oya": ("si", "Nanu Oya"),
    "nuwara eliya": ("si", "Nuvara Eliya"),
    "pattipola": ("si", "Pattipola"),
    "demodara": ("si", "Demodara"),
    "darjeeling": ("en", "Darciling"),
    "kanchenjunga": ("en", "Kançencunga"),
    "batasia loop": ("en", "Batazya Lup"),
    "ghum": ("en", "Gum"),

    # South Africa — Rovos Rail
    "rovos rail": ("en", "Rovos Reyl"),
    "rovos": ("en", "Rovos"),
    "rohan vos": ("af", "Rohan Fos"),
    "cape town": ("en", "Keyp Tavn"),
    "pretoria": ("en", "Pretorya"),
    "kimberley": ("en", "Kimbırli"),
    "witwatersrand": ("af", "Vitvatırsrand"),
    "johannesburg": ("en", "Cohannesburg"),
    "matjiesfontein": ("af", "Matyisfonteyn"),
    "hex river": ("en", "Heks Rivır"),
    "karoo": ("af", "Karu"),

    # Japan — Sunrise Express
    "sunrise express": ("en", "Sanrayz Ekspres"),
    "sunrise izumo": ("en", "Sanrayz İzumo"),
    "sunrise seto": ("en", "Sanrayz Seto"),
    "tokyo": ("ja", "Tokyo"),
    "honshu": ("ja", "Honşu"),
    "shikoku": ("ja", "Şikoku"),
    "yokohama": ("ja", "Yokohama"),
    "shizuoka": ("ja", "Şizuoka"),
    "okayama": ("ja", "Okayama"),
    "izumo taisha": ("ja", "İzumo Tayşa"),
    "izumo": ("ja", "İzumo"),
    "seto": ("ja", "Seto"),
    "fuji": ("ja", "Fuci"),
    "shinkansen": ("ja", "Şinkansen"),

    # Australia & Germany/Europe general showcase terms
    "indian pacific": ("en", "İndiyan Pasifik"),
    "nullarbor": ("en", "Nalarbor"),
    "champs-élysées": ("fr", "Şanzelize"),
    "schloss neuschwanstein": ("de", "Şlos Noyşvanştayn"),
    "neuschwanstein": ("de", "Noyşvanştayn"),
}

# Precompile lexicon regex patterns sorted longest-first for greedy phrase matching
_LEXICON_KEYS_SORTED = sorted(PRONUNCIATION_LEXICON.keys(), key=len, reverse=True)
_LEXICON_PATTERN = re.compile(
    r"(?<![A-Za-z0-9ÇĞIİÖŞÜçğıöşüÀ-ÿÅØÆåøæ])("
    + "|".join(re.escape(k) for k in _LEXICON_KEYS_SORTED)
    + r")('[a-zçğıöşüA-ZÇĞIİÖŞÜ]+)?(?![A-Za-z0-9ÇĞIİÖŞÜçğıöşüÀ-ÿÅØÆåøæ])",
    flags=re.IGNORECASE,
)

# Common Turkish words, roots, geographic nouns, and unaccented headings to NEVER mark foreign
TURKISH_COMMON_WORDS = {
    "acik", "adam", "adem", "adi", "adim", "afrika", "agir", "agac", "agaclari",
    "agustos", "ahsap", "akdeniz", "akip", "akşam", "aksam", "alpler", "alplere",
    "alpleri", "alplerin", "altin", "altinda", "amac", "amerika", "an", "ana",
    "anadolu", "anda", "ankara", "antik", "aralik", "arac", "ara", "arasinda",
    "arjantin", "arka", "arkasinda", "arkasindaki", "arnavut", "artik", "asagi",
    "asagida", "asagisinda", "asirlik", "asya", "at", "ates", "atlantik", "avrupa",
    "avustralya", "avusturya", "ay", "ayak", "ayin", "aylik", "ayni", "ayrilis",
    "az", "azami", "baba", "baca", "baharat", "bahar", "bahce", "bahceleri",
    "bakis", "baktiginizda", "balkon", "balik", "balikci", "banliyo", "banti",
    "bas", "basamak", "basari", "basamakli", "basit", "baskent", "baslangic",
    "baslik", "basur", "bati", "batisi", "batmaya", "bayrak", "bazilika",
    "beklenen", "belirtilmedi", "belki", "ben", "bende", "beni", "benim",
    "benzer", "beraber", "beton", "betondan", "beyaz", "bilet", "bilgi", "bilim",
    "bin", "bir", "birakip", "biraktigimi", "birazdan", "birden", "birer",
    "biri", "birinci", "birkac", "birlesik", "birlikte", "bitti", "bitis",
    "biz", "bize", "bizi", "bizim", "bogaz", "bolge", "bolgesine", "boşluk",
    "bosluk", "bozkir", "bozkirlar", "brazilya", "britanya", "bu", "bucuk",
    "bugun", "buhar", "buharli", "bulgaristan", "bulut", "bulutlar", "bulutlarin",
    "bunlar", "bunu", "burada", "buradan", "burasi", "buzul", "buzullar",
    "buzullardan", "buyuk", "buyuleyici", "cam", "camli", "can", "canli", "cay",
    "cehennem", "cevre", "ceyrek", "ceyreginde", "cift", "cikis", "cicek",
    "ciceklerle", "cilali", "col", "colu", "cosku", "coskuyla", "cunku",
    "dag", "daglar", "daglara", "daglari", "daglarin", "daglarinda", "daha",
    "dahil", "daima", "dairesel", "dakika", "dans", "dar", "de", "dec",
    "defa", "degil", "dekor", "demek", "demir", "demiryolu", "demiryolları",
    "deneyim", "deniz", "denize", "derece", "derecelik", "derin", "derinligi",
    "detay", "detayli", "dev", "devam", "devasa", "devlet", "devir", "devri",
    "dis", "disli", "dizel", "dizi", "dogal", "doga", "dogru", "dogu",
    "doksan", "dokuz", "dolu", "donemus", "donmus", "donus", "dost", "doyumsuz",
    "dudugu", "duduk", "duman", "dumani", "dunya", "durak", "duragi", "durdugunda",
    "duvar", "duz", "ebedi", "edebiyat", "edilen", "ediyor", "egim", "ekim",
    "ekonomik", "ekose", "ekspres", "ekspresi", "el", "eldivenli", "elektrik",
    "elektrikli", "elmas", "en", "enfes", "engin", "entrika", "erken", "eski",
    "esliginde", "etabi", "etegi", "etrafi", "etrafina", "ev", "evleri", "eylul",
    "fakat", "fark", "feribot", "fethi", "final", "firtina", "fisilti",
    "fisiltilar", "fiyordun", "fiyort", "fiyortlar", "fiyortlarin", "fotograf",
    "fransa", "fransiz", "gar", "gari", "gece", "geceden", "geceyi", "gecen",
    "gecis", "gecidi", "gecit", "gecitleri", "geleneksel", "gelir", "genis",
    "gercek", "gerek", "geride", "geri", "gezgin", "gezginin", "gezi", "gibi",
    "gider", "gidis", "gidiste", "girdi", "giris", "gizem", "gizemli", "gizli",
    "goce", "goge", "gokyuzu", "gokyuzune", "gol", "golgesi", "golgesinde",
    "golu", "goren", "gorkemli", "gorunen", "gorunmez", "gosteri", "goz",
    "granit", "gri", "guclu", "gun", "gunaydin", "gunduz", "gunes", "gunesi",
    "guney", "gurme", "gururu", "guzel", "guzergah", "guzergahi", "hadise",
    "hafif", "hakiki", "hala", "halinde", "halk", "ham", "hangi", "harika",
    "harikalar", "harikasi", "harita", "hat", "hatta", "hatti", "hattinda",
    "hava", "havada", "havadaki", "havanin", "havza", "havzasi", "hayal",
    "hayat", "hayran", "hazir", "hep", "her", "heybet", "heybetli", "heybe",
    "heybesi", "hiz", "hizla", "hizli", "hint", "hindistan", "his", "hikaye",
    "hikayeler", "huzur", "ic", "icin", "icinde", "icindeki", "ideal",
    "ihrac", "iki", "ikinci", "ikonik", "ile", "ileri", "ilk", "ilkbahar",
    "ilginc", "in", "inanilmaz", "ince", "ingiliz", "ingiltere", "inis",
    "insan", "insa", "interaktif", "ipe", "irtifa", "iskandinav", "iskoc",
    "iskocya", "istanbul", "istasyon", "istasyonu", "istasyona", "isvicre",
    "italya", "italyan", "itibaren", "iyi", "iz", "izinde", "izle", "izlemek",
    "japon", "japonya", "kac", "kadar", "kadife", "kafes", "kahve", "kale",
    "kalesi", "kalin", "kalkis", "kalp", "kalbi", "kalbine", "kamara",
    "kanada", "kanal", "kanali", "kanyon", "kanyonlar", "kanyonlari", "kanyonu",
    "kapali", "kapi", "kapisi", "kar", "kara", "karli", "karsi", "karsilama",
    "kasaba", "kasabasi", "kavis", "kaya", "kayalik", "kayin", "kayip", "kayi",
    "kedi", "kemer", "kemerli", "kenar", "kenari", "kenarinda", "kendi",
    "kendisidir", "kent", "kentin", "kesif", "kesintisiz", "kestane", "ki",
    "kilise", "kilometre", "kir", "kirmizi", "kis", "kisa", "kisin", "kisim",
    "kisminda", "kitap", "kitalar", "kiyi", "kiyilari", "kiyisinda", "kizil",
    "klan", "klasik", "koca", "koku", "kokulu", "kokusu", "kolay", "kollari",
    "koltuk", "koltugu", "kompartiman", "komur", "kondüktor", "konduktor",
    "konfor", "kopru", "kopruler", "korku", "koridor", "koy", "koyu", "koyler",
    "kral", "krallar", "kraliyet", "krallik", "kristal", "kriz", "kucak",
    "kucuk", "kule", "kulesi", "kumsal", "kumsallar", "kurulu", "kus",
    "kuzey", "kuzeyin", "kuyu", "lezzet", "lezzetler", "liman", "limani",
    "lokomotif", "lokomotifi", "luks", "macera", "madde", "maden", "madenci",
    "mahsur", "makale", "maksimum", "manzara", "manzaralar", "manzarali",
    "masal", "masali", "masa", "mavi", "maya", "mecbur", "medeniyet",
    "mekan", "mekanizma", "melodi", "merdiven", "merdiveni", "mermer",
    "mesafe", "metre", "metrede", "mevki", "mevsim", "meydan", "mil",
    "milli", "miras", "mitoloji", "modern", "mola", "molasi", "mucize",
    "muhendislik", "musait", "mutlaka", "muze", "muzigi", "narin", "nasil",
    "ne", "neden", "nefes", "nehir", "nehri", "nehirler", "neptun", "nereye",
    "nihayet", "nokta", "noktasi", "norvec", "nostalji", "nostaljik", "notlar",
    "o", "okyanus", "oldu", "olan", "olarak", "olay", "on", "once", "oncelikle",
    "onde", "one", "onemli", "onunde", "onun", "oraya", "orman", "ormanlar",
    "orta", "ortasinda", "otantik", "otel", "otuz", "oturarak", "ova", "ovasi",
    "oyuncak", "ozel", "ozellik", "ozet", "pahali", "palmiye", "palmiyeler",
    "palmiyelere", "panoramik", "parca", "park", "parki", "pasaport",
    "pasaportu", "pasifik", "patika", "patikasi", "pelus", "pencere",
    "pencereden", "pencereleri", "peron", "peronda", "peronu", "peru",
    "peynir", "pinar", "pirinc", "pitoresk", "pratik", "prens", "pus",
    "puslu", "rakim", "rakimli", "ray", "rayha", "rayhasi", "raylar", "raylari",
    "raylarin", "rehber", "renk", "rengarenk", "ressam", "ressamlar", "rezerve",
    "rezervasyon", "ritmik", "romanya", "rota", "rotasi", "rotayi", "ruh", "ruhu",
    "ruzgar", "ruzgarı", "saat", "saatlerinde", "sabah", "sadece", "saf",
    "safari", "saga", "sagda", "saha", "sahadan", "sahip", "sahne", "sahneler",
    "sakin", "salonu", "saniye", "sanli", "sanki", "sari", "sarmal", "sarp",
    "savas", "sayfa", "sefer", "sehir", "selale", "selalesi", "selam",
    "serin", "serinligi", "serinliginde", "seruven", "seruveni", "ses",
    "sessiz", "seyahat", "seyahatname", "seyahatnamesi", "seylan", "sezon",
    "si", "sicak", "sierra", "sis", "sisli", "siyah", "sn", "sofra", "soguk",
    "sol", "solda", "son", "sonbahar", "sonra", "sonsuz", "sonunda",
    "soyle", "su", "sular", "sularina", "sulu", "sur", "sure", "suresi",
    "surgulu", "suslu", "sut", "suzulen", "suzuluyor", "şampanya", "şark",
    "taban", "tabaninda", "tadin", "tahmini", "takip", "tam", "tane", "tanidik",
    "tanik", "tanigi", "tanri", "taraf", "tarafinda", "tarih", "tarihi",
    "tas", "tasiyan", "tatmak", "tavan", "tekerlek", "teknoloji", "tek",
    "temiz", "temizleyicileri", "tepe", "tepeler", "tepeleri", "tercih",
    "tercihi", "tika", "tikirtisi", "tirmanan", "tirmanis", "tislama",
    "toprak", "toplam", "toplayicilari", "tren", "treni", "trenin",
    "trenlerin", "tunel", "tuneller", "tur", "turkiye", "turkuaz", "tutkusu",
    "tuzlu", "tuyolar", "uc", "ucurum", "ugurlanis", "ulasim", "ulke",
    "uluslararasi", "unutulmaz", "uzanan", "uzantisi", "uzerinde", "uzun",
    "vadi", "vadide", "vadiler", "vadinin", "vadisi", "vadisine", "vagon",
    "vagonlar", "vagonlari", "vagonu", "vaha", "vahsi", "vals", "var",
    "varis", "ve", "vesika", "vesikasi", "veya", "viyadug", "viyadugu",
    "viyaduk", "viyadukler", "vize", "yagmur", "yakinda", "yaklasik", "yalniz",
    "yamaç", "yanca", "yaninda", "yankilanan", "yapay", "yapimi", "yapi",
    "yaratici", "yari", "yasam", "yatak", "yatakli", "yaygin", "yayin",
    "yaz", "yazi", "yedi", "yemek", "yemyeşil", "yemyesil", "yeni", "yer",
    "yeralti", "yerel", "yesil", "yeter", "yil", "yillar", "yildiz", "yine",
    "yogun", "yol", "yolcu", "yolcular", "yolculuk", "yolculugun", "yon",
    "yore", "yoresel", "yukari", "yukarida", "yuksek", "yumusak", "yuruyus",
    "yuz", "yuzyil", "zaman", "zamanda", "zarafet", "zarif", "zeka", "zengin",
    "zikzak", "zirve", "zirvede", "zirveler", "zirvelere", "zirvesi",
    "zirvesine", "ziyaret", "zumrut",
}

# Note: Never include native Turkish letters (ç, ğ, ı, İ, ö, ş, ü, â, î, û) in FOREIGN_CHARS_STRICT!
TURKISH_CHARS_STRICT = set("ğğıİıİşŞ")
FOREIGN_CHARS_STRICT = set("qwxQWXåøæÅØÆñÑéèêëïôùàìòáíóúÉÈÊËÏÔÙÀÌÒÁÍÓÚ")


def _normalize_ascii_lower(word):
    return (
        word.lower()
        .replace("ç", "c")
        .replace("ğ", "g")
        .replace("ı", "i")
        .replace("i̇", "i")
        .replace("ö", "o")
        .replace("ş", "s")
        .replace("ü", "u")
    )


def detect_route_languages(country="", title="", text=""):
    """Infer ordered foreign language code(s) for a railway route."""
    hay = f"{country} {title} {text[:800]}".lower()
    langs = []

    def add(code):
        if code not in langs:
            langs.append(code)

    if any(k in hay for k in ("iskoç", "scot", "birleşik krallık", "ingiltere", "highland", "jacobite", "kanada", "canad", "abd", "amerika", "rocky", "california", "avustralya", "güney afrika")):
        add("en")
    if any(k in hay for k in ("italya", "italy", "ticino", "tiçino", "piyemonte", "centovalli", "vigezzina", "domodossola", "locarno", "tirano", "venedik", "bernina", "alp grüm")):
        add("it")
    if any(k in hay for k in ("fransa", "france", "paris", "gare de", "lalique", "côte d'azur", "simplon")):
        add("fr")
    if any(k in hay for k in ("norveç", "norway", "flåm", "flam", "aurland", "kjosfossen", "myrdal")):
        add("no")
    if any(k in hay for k in ("isviçre", "swiss", "alpler", "chur", "landwasser", "zermatt", "glacier", "almanya", "avusturya")):
        add("de")
    if any(k in hay for k in ("arjantin", "argentina", "peru", "şili", "ispanya", "nubes", "polvorilla", "quebrada", "machu picchu")):
        add("es")
    if any(k in hay for k in ("japon", "japan", "tokyo", "honshu", "shikoku", "izumo", "shizuoka", "fuji", "shinkansen")):
        add("ja")
    if any(k in hay for k in ("güney afrika", "rovos", "matjiesfontein", "witwatersrand", "karoo")):
        add("af")
    if any(k in hay for k in ("sri lanka", "seylan", "kandy", "peradeniya", "ella", "nuwara")):
        add("si")

    if not langs:
        add("en")
    return langs


def is_turkish_word(stem):
    """Return True if token stem is unmistakably Turkish (never to be foreign-phoneticized)."""
    if not stem:
        return True
    if any(ch in TURKISH_CHARS_STRICT for ch in stem):
        # Strictly Turkish letters g-breve, dotless-i, dotted-I, s-cedilla (note 'ş'/'ç' appear only inside already-Turkish words unless lexicon matches)
        # Wait: ensure foreign diacritics don't sneak in
        if not any(ch in FOREIGN_CHARS_STRICT for ch in stem):
            return True

    norm = _normalize_ascii_lower(stem)
    if norm in TURKISH_COMMON_WORDS:
        return True

    # Pure lowercase ASCII with Turkish-compatible structure & suffixes and no foreign letters
    if stem.islower() and not any(ch in FOREIGN_CHARS_STRICT for ch in stem):
        if not re.search(r"(?:sh|th|ph|gh|sch|kj|fj|eau|aux|eux|tion|sion)", norm):
            return True

    # Capitalized Turkish words ending with common Turkish nominal suffixes (if no foreign markers)
    if not any(ch in FOREIGN_CHARS_STRICT for ch in stem) and not re.search(r"(?:sh|th|ph|gh|ch|ck|qu|sch|kj|fj|eau|aux|eux|ee|oo|tion|sion)", norm):
        if any(ch in "çöüÇÖÜ" for ch in stem) and len(stem) >= 4:
            return True

    return False


def is_foreign_token(stem, context_langs):
    """Determine if a standalone word stem is a non-Turkish place/local name."""
    if not stem or len(stem) <= 1 or stem.isdigit():
        return False, "tr"
    if stem.isupper() and len(stem) <= 4:
        # Acronyms like ABD, VIP, CIWL (unless lexicon handled CIWL)
        return False, "tr"
    if is_turkish_word(stem):
        return False, "tr"

    primary = context_langs[0] if context_langs else "en"
    lower = stem.lower()

    # Definite foreign orthography indicators
    if any(ch in FOREIGN_CHARS_STRICT for ch in stem):
        if any(ch in "åøæÅØÆ" for ch in stem):
            return True, "no"
        if any(ch in "ñáíóúÑ" for ch in stem):
            return True, "es"
        if any(ch in "éèêàùÉÈÊ" for ch in stem):
            return True, "fr" if "fr" in context_langs else primary
        return True, primary

    if not stem[0].isupper():
        return False, "tr"

    # Strong foreign digraphs / suffix clusters on capitalized Proper Nouns
    if re.search(r"(?:sch|stein$|burg$|berg$|dorf$|stadt$|hof$)", lower):
        return True, "de" if "de" in context_langs else primary
    if re.search(r"(?:kjos|kj|fj|fjord|bana$|fossen$|dalen$)", lower):
        return True, "no" if "no" in context_langs else primary
    if re.search(r"(?:eau|aux|eux|ois|ville$|mont$|champs)", lower):
        return True, "fr" if "fr" in context_langs else primary
    if re.search(r"(?:gli|gn|zz|cc|cci$|ggio|ttore|giore$)", lower):
        return True, "it" if "it" in context_langs else primary
    if re.search(r"(?:ll|ñ|qu|ez$|os$|del$)", lower) and "es" in context_langs:
        return True, "es"
    if re.search(r"(?:sh|ch|th|ph|gh|ck|ee|oo|tion|sion|shire$|ham$|ford$|mouth$|gate$|ridge$|land$|stone$|wood$|house$|park$|town$|river$|hill$|port$|bay$)", lower):
        if "ja" in context_langs and re.search(r"^(?:sh|ch|[kstnhmyrwgzdbp][aeiou])", lower) and re.search(r"[aeiou]$", lower):
            return True, "ja"
        return True, "en" if "en" in context_langs else primary
    if re.search(r"(?:tt$|ss$|ff$)", lower) and len(lower) >= 5:
        return True, primary

    return False, "tr"


def _g2p_convert(word, lang):
    """Rule-based language-specific Grapheme-to-Phoneme approximation into Turkish reading."""
    w = word.strip()
    if not w:
        return w
    was_cap = w[0].isupper()
    s = w.lower()

    if lang == "no":
        s = re.sub(r"^kj", "ş", s)
        s = s.replace("kj", "ş").replace("skj", "ş").replace("sj", "ş")
        s = s.replace("fj", "fy").replace("å", "o").replace("ø", "ö").replace("æ", "e")
        s = s.replace("ei", "ey").replace("øy", "öy").replace("au", "av")
        s = s.replace("j", "y").replace("w", "v").replace("q", "k")

    elif lang == "de":
        s = s.replace("tsch", "ç").replace("sch", "ş").replace("ch", "h")
        s = s.replace("stein", "ştayn")
        s = re.sub(r"^st", "şt", s).replace("sp", "şp")
        s = s.replace("ei", "ay").replace("ie", "ii").replace("eu", "oy").replace("äu", "oy")
        s = s.replace("ä", "e").replace("w", "v").replace("v", "f").replace("z", "ts")
        s = s.replace("j", "y").replace("ß", "ss")
        s = re.sub(r"er$", "ır", s)

    elif lang == "fr":
        s = s.replace("eau", "o").replace("aux", "o").replace("eux", "ö")
        s = s.replace("ch", "ş").replace("qu", "k").replace("ou", "u").replace("oi", "va")
        s = s.replace("au", "o").replace("ai", "e").replace("é", "e").replace("è", "e").replace("ê", "e")
        s = s.replace("ç", "s").replace("gn", "ny").replace("ée", "e").replace("j", "j")
        s = re.sub(r"[stxz]$", "", s)
        s = re.sub(r"e$", "", s) if len(s) > 3 else s

    elif lang == "it":
        s = s.replace("gli", "li").replace("gn", "ny").replace("sch", "sk")
        s = s.replace("chi", "ki").replace("che", "ke").replace("ghi", "gi").replace("ghe", "ge")
        s = s.replace("ci", "çi").replace("ce", "çe").replace("gi", "ci").replace("ge", "ce")
        s = s.replace("zz", "ts").replace("c", "k").replace("kç", "ç")

    elif lang == "es":
        s = s.replace("que", "ke").replace("qui", "ki").replace("ch", "ç")
        s = s.replace("ll", "y").replace("ñ", "ny").replace("j", "h")
        s = s.replace("ge", "he").replace("gi", "hi").replace("v", "b")
        s = s.replace("z", "s").replace("ce", "se").replace("ci", "si").replace("c", "k")

    elif lang == "ja":
        s = s.replace("sh", "ş").replace("ch", "ç").replace("ts", "ts")
        s = s.replace("j", "c").replace("ō", "o").replace("ū", "u")

    elif lang == "af":
        s = s.replace("tjie", "ti").replace("oe", "u").replace("ui", "öy")
        s = s.replace("oo", "o").replace("ee", "e").replace("ij", "ey").replace("w", "v").replace("v", "f")

    else:  # English / Scottish default G2P
        s = s.replace("tion", "şın").replace("sion", "jın").replace("ture", "çır")
        s = s.replace("igh", "ay").replace("ough", "o").replace("eigh", "ey")
        s = s.replace("sch", "sk").replace("sh", "ş").replace("ch", "ç").replace("th", "t")
        s = s.replace("ph", "f").replace("qu", "kv").replace("ck", "k")
        s = s.replace("gh", "").replace("wh", "v").replace("w", "v")
        s = s.replace("ee", "i").replace("oo", "u").replace("oa", "o").replace("ai", "ey")
        s = s.replace("ay", "ey").replace("ow", "ov").replace("x", "ks").replace("q", "k")
        s = re.sub(r"c([ei])", r"s\1", s)
        s = s.replace("c", "k")
        s = s.replace("j", "c")
        s = re.sub(r"([a-z])e$", r"\1", s) if len(s) > 4 else s

    s = re.sub(r"\s+", " ", s).strip()
    if was_cap and s:
        # Preserve Turkish İ/I casing on capitalization
        first = "İ" if s[0] == "i" else s[0].upper()
        s = first + s[1:]
    return s


_GEMINI_CACHE = {}


def _try_gemini_phoneticize(unknown_words, langs):
    """Optional Tier 2 Gemini fallback ONLY when unknown foreign words exist & AIza key is configured."""
    if not unknown_words or not CONFIG_FILE.exists():
        return {}
    try:
        cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}
    key = (cfg.get("gemini_api_key") or "").strip()
    if not key.startswith("AIza"):
        return {}

    needed = [w for w in unknown_words if w.lower() not in _GEMINI_CACHE]
    if not needed:
        return {w: _GEMINI_CACHE[w.lower()] for w in unknown_words if _GEMINI_CACHE.get(w.lower())}

    lang_desc = ", ".join(LANGUAGE_LABELS.get(c, c) for c in langs[:3])
    prompt = (
        f"Convert each non-Turkish place/name ({lang_desc}) into how a Turkish speaker reads its native pronunciation using ONLY Turkish letters. "
        f"Return pure JSON object {{\"word\": \"TurkishPhonetic\"}}. Words: {json.dumps(needed, ensure_ascii=False)}"
    )
    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-1.5-flash:generateContent?key={key}"
    payload = json.dumps({"contents": [{"parts": [{"text": prompt}]}]}).encode("utf-8")
    req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=4) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            raw = data["candidates"][0]["content"]["parts"][0]["text"].strip()
            raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw)
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                for k, v in parsed.items():
                    if isinstance(k, str) and isinstance(v, str) and v.strip():
                        _GEMINI_CACHE[k.lower()] = v.strip()
    except Exception:
        pass
    return {w: _GEMINI_CACHE[w.lower()] for w in unknown_words if _GEMINI_CACHE.get(w.lower())}


def _normalize_spoken_symbols(text):
    """Make measurements and typography speak smoothly in Turkish TTS."""
    t = text or ""
    t = re.sub(r"~\s*(\d+)", r"yaklaşık \1", t)
    t = re.sub(r"(\d+(?:[.,]\d+)?)\s*km\b", r"\1 kilometre", t, flags=re.IGNORECASE)
    t = re.sub(r"(\d+(?:[.,]\d+)?)\s*m\b", r"\1 metre", t, flags=re.IGNORECASE)
    t = re.sub(r"(\d+(?:[.,]\d+)?)\s*sa\b", r"\1 saat", t, flags=re.IGNORECASE)
    t = t.replace("—", ", ").replace("•", ". ").replace("/", ", ")
    t = re.sub(r"\s+", " ", t).strip()
    return t


def analyze_and_prepare_narration(text, country="", title="", mode="phonetic_tr", use_gemini=False):
    """
    Analyze text to distinguish Turkish from non-Turkish place/regional terms.
    Returns dict with original, spoken_tr, segments (for multilingual_tts),
    detected_languages, and deduplicated replacements list.
    """
    context_langs = detect_route_languages(country=country, title=title, text=text)
    normalized = _normalize_spoken_symbols(text)

    replacements = []
    seen_pairs = set()

    def record_rep(orig_phrase, phonetic_phrase, lang_code):
        key = (orig_phrase.lower(), phonetic_phrase.lower())
        if key not in seen_pairs and orig_phrase.lower() != phonetic_phrase.lower():
            seen_pairs.add(key)
            replacements.append({
                "original": orig_phrase,
                "phonetic": phonetic_phrase,
                "lang": lang_code,
                "lang_label": LANGUAGE_LABELS.get(lang_code, lang_code),
            })

    # Step 1: Identify Tier 1 lexicon spans cleanly
    # Mark spans on normalized text: list of (start, end, orig, phonetic, lang, has_suffix)
    lex_spans = []
    for m in _LEXICON_PATTERN.finditer(normalized):
        lex_key = m.group(1).lower()
        suffix = m.group(2) or ""
        lang_code, phon = PRONUNCIATION_LEXICON[lex_key]
        orig_phrase = m.group(1)
        lex_spans.append((m.start(), m.end(), orig_phrase, suffix, phon, lang_code))

    # Step 2: Scan non-lexicon slices for unknown foreign proper nouns (Tier 2/3)
    token_re = re.compile(r"([A-Za-zÇĞIİÖŞÜçğıöşüÀ-ÿÅØÆåøæ]+(?:'[a-zçğıöşüA-ZÇĞIİÖŞÜ]+)?)")
    extra_unknown = []
    cursor = 0
    non_lex_slices = []
    for st, en, orig_p, suf, phon, lang_c in lex_spans:
        if st > cursor:
            non_lex_slices.append((cursor, st, normalized[cursor:st]))
        cursor = en
    if cursor < len(normalized):
        non_lex_slices.append((cursor, len(normalized), normalized[cursor:]))

    unknown_candidates = []
    for s_off, _, chunk in non_lex_slices:
        for tm in token_re.finditer(chunk):
            full_tok = tm.group(1)
            if "'" in full_tok:
                stem, suf = full_tok.split("'", 1)
                suf = "'" + suf
            else:
                stem, suf = full_tok, ""
            is_for, f_lang = is_foreign_token(stem, context_langs)
            if is_for:
                unknown_candidates.append((s_off + tm.start(), s_off + tm.end(), stem, suf, f_lang))
                extra_unknown.append(stem)

    gemini_map = _try_gemini_phoneticize(list(dict.fromkeys(extra_unknown)), context_langs) if (use_gemini and extra_unknown) else {}

    all_spans = []
    for st, en, orig_p, suf, phon, lang_c in lex_spans:
        all_spans.append((st, en, orig_p, suf, phon, lang_c))
    for st, en, stem, suf, f_lang in unknown_candidates:
        phon = gemini_map.get(stem) or _g2p_convert(stem, f_lang)
        all_spans.append((st, en, stem, suf, phon, f_lang))

    all_spans.sort(key=lambda x: x[0])

    # Build spoken_tr string & multilingual segments cleanly
    out_tr_parts = []
    segments = []  # [{"lang": code, "text": txt}]
    pos = 0
    detected_lang_codes = []

    def push_seg(seg_lang, seg_txt):
        if not seg_txt:
            return
        if segments and segments[-1]["lang"] == seg_lang:
            segments[-1]["text"] += seg_txt
        elif seg_txt.strip(" ,.;:!?()-"):
            segments.append({"lang": seg_lang, "text": seg_txt})
        elif segments:
            segments[-1]["text"] += seg_txt
        else:
            segments.append({"lang": "tr", "text": seg_txt})

    for st, en, orig_p, suf, phon, lang_c in all_spans:
        if lang_c not in detected_lang_codes:
            detected_lang_codes.append(lang_c)
        if st > pos:
            plain = normalized[pos:st]
            out_tr_parts.append(plain)
            push_seg("tr", plain)

        # Spoken Turkish phonetic form keeps attached Turkish suffix naturally
        out_tr_parts.append(phon + suf)
        record_rep(orig_p, phon, lang_c)

        # Multilingual TTS splits standalone foreign phrases without Turkish apostrophe suffixes
        if mode == "multilingual_tts" and not suf and len(orig_p) >= 3:
            tts_lang = TTS_LANG_MAP.get(lang_c, "en")
            push_seg(tts_lang, orig_p)
        else:
            push_seg("tr", phon + suf)

        pos = en

    if pos < len(normalized):
        tail = normalized[pos:]
        out_tr_parts.append(tail)
        push_seg("tr", tail)

    spoken_tr = re.sub(r"\s+", " ", "".join(out_tr_parts)).strip()
    clean_segments = [
        {"lang": seg["lang"], "text": re.sub(r"\s+", " ", seg["text"]).strip()}
        for seg in segments
        if seg["text"].strip()
    ]
    if not clean_segments and spoken_tr:
        clean_segments = [{"lang": "tr", "text": spoken_tr}]

    lang_objs = [
        {"code": c, "label": LANGUAGE_LABELS.get(c, c)}
        for c in (detected_lang_codes or context_langs[:1])
        if c != "tr"
    ]

    return {
        "original": text,
        "spoken_tr": spoken_tr,
        "segments": clean_segments,
        "detected_languages": lang_objs,
        "replacements": replacements,
    }


def preview_route_pronunciations(story_dict):
    """Aggregate language detection and pronunciation mappings across all scenes of a route."""
    country = story_dict.get("country", "")
    title = story_dict.get("title", "")
    scenes = story_dict.get("scenes", [])

    agg_langs = {}
    agg_reps = []
    seen_rep_keys = set()
    scene_previews = []

    for idx, sc in enumerate(scenes, start=1):
        res = analyze_and_prepare_narration(
            sc.get("narration", ""),
            country=country,
            title=title,
            mode="phonetic_tr",
            use_gemini=False,
        )
        for lo in res["detected_languages"]:
            agg_langs[lo["code"]] = lo["label"]
        for rep in res["replacements"]:
            k = (rep["original"].lower(), rep["phonetic"].lower())
            if k not in seen_rep_keys:
                seen_rep_keys.add(k)
                agg_reps.append(rep)
        scene_previews.append({
            "scene": idx,
            "kind": sc.get("kind", ""),
            "original": res["original"],
            "spoken_tr": res["spoken_tr"],
        })

    if not agg_langs:
        for code in detect_route_languages(country=country, title=title):
            if code != "tr":
                agg_langs[code] = LANGUAGE_LABELS.get(code, code)

    return {
        "success": True,
        "route_id": story_dict.get("id", ""),
        "title": title,
        "country": country,
        "detected_languages": [{"code": k, "label": v} for k, v in agg_langs.items()],
        "replacements": agg_reps,
        "scenes": scene_previews,
    }
