# Jurnal BTC/Aur în Notion

Patru pagini în Notion, umplute automat în fiecare oră:

1. **Știri economice**, pe categorii (piețe, bănci centrale, inflație, energie, muncă, România)
2. **Bitcoin și crypto**: prețuri live (widget) și știri
3. **Aur**: preț live (widget), știri și top 40 țări după rezervele de aur, cu schimbarea față de raportarea anterioară
4. **Trenduri crypto**: cele mai căutate monede pe CoinGecko azi, plus de câte zile apar în top pe 7 și 30 de zile

Totul e gratuit: Notion Free, GitHub (repo public, GitHub Actions și GitHub Pages), CoinGecko Demo, fluxuri RSS și xaus.com.

## Instalare (o singură dată, ~15 minute)

### 1. Notion
1. Creează o pagină goală numită **Jurnal BTC/Aur**.
2. Mergi la https://www.notion.so/profile/integrations, apasă **New integration**, tip **Internal**, alege workspace-ul tău și salvează. Copiază **Internal Integration Secret** (începe cu `ntn_`).
3. Deschide pagina Jurnal BTC/Aur → meniul `•••` → **Connections** → adaugă integrarea creată.
4. Copiază linkul paginii (Share → Copy link). Ultimele 32 de caractere din link sunt ID-ul paginii.

### 2. CoinGecko (opțional, dar recomandat)
Fă-ți cont gratuit pe https://www.coingecko.com/en/api/pricing (planul **Demo**) și copiază cheia.

### 3. GitHub
1. Creează un repo **public** nou (ex. `jurnal-btc-aur`) și urcă în el toate fișierele din acest folder, inclusiv `.github`. Codul nu conține nicio cheie, cheile stau în Secrets.
2. Settings → Secrets and variables → Actions → **New repository secret**, de trei ori:
   - `NOTION_TOKEN` = secretul integrării Notion
   - `NOTION_PARENT_PAGE` = linkul sau ID-ul paginii Jurnal BTC/Aur
   - `COINGECKO_API_KEY` = cheia CoinGecko (dacă ai făcut-o)
3. Settings → Pages → Source: **Deploy from a branch**, branch `main`, folder `/docs`. După un minut widget-urile sunt la `https://<user>.github.io/<repo>/btc.html`.
4. Actions → **Actualizare Notion** → **Run workflow** (bifează „Reincarca rezervele de aur”). La prima rulare se creează singure cele 4 pagini și tabelele. Apoi rulează singur în fiecare oră.

## Bine de știut
- **Prețurile** din widget-uri sunt live (TradingView). Restul se actualizează din oră în oră.
- **Știrile** mai vechi de 7 zile se arhivează automat (le găsești în Trash în Notion).
- **Trenduri 7/30 de zile**: scriptul salvează topul zilnic, deci coloanele se umplu pe parcurs (după 7, respectiv 30 de zile sunt complete).
- **Rezervele de aur** se reîncarcă o dată pe zi; țările raportează lunar sau trimestrial, cu ~2 luni întârziere.
- Dacă widget-ul nu apare în Notion, șterge blocul și pune-l manual: scrie `/embed` și lipește linkul `.../btc.html` sau `.../aur.html`.
- Poți schimba categoriile de știri în `scripts/update.py` (secțiunile `ECON_FEEDS`, `CRYPTO_FEEDS`, `GOLD_FEEDS`).
- Ca să dai acces altcuiva: Share pe pagina Jurnal BTC/Aur → invită ca guest (planul gratuit permite 10).
