# SennaAssistant — stanje repozitorija

**Stanje:** 2026-12-06  
**Izvor istine:** grana `main`, repozitorij `Mrva007/SennaAssistant`.

## Arhitektura

SennaAssistant je lokalni modularni AI asistent po principu **Thin Core, fat satellites**. Core pruža FastAPI API, autentifikaciju, SQLite, dinamički loader i CLI runner. Satelit moduli se definišu preko `manifest.json`; deklarisane CLI akcije mogu koristiti GUI i AI Agent.

## Struktura foldera i ključnih fajlova

```text
SennaAssistant/
├── core/
│   ├── main.py          # FastAPI rute, autentifikacija, admin, Vault i WebSocket
│   ├── auth.py          # PBKDF2 hash lozinki, sesije, provjere prava
│   ├── database.py      # SQLite konekcija, inicijalizacija i migracije
│   ├── loader.py        # Učitavanje modula iz manifest.json
│   ├── runner.py        # CLI izvršavanje i logovanje
│   ├── agent.py         # Agent petlja i pozivanje modula/alata
│   └── llm_router.py    # Lokalni Ollama modeli i LLM komunikacija
├── gui/
│   ├── index.html       # Glavni GUI shell
│   ├── app.js           # Login, navigacija, postavke i učitavanje modula
│   ├── style.css        # Zajednički stilovi i Dark/Light varijable
│   └── i18n/            # bs.json, en.json, fr.json
├── modules/
│   ├── system_info/     # manifest.json, cli.py, ui.html
│   ├── ai_agent/        # manifest.json, ui.html
│   ├── admin/           # manifest.json, ui.html
│   └── vault/           # manifest.json, cli.py, service.py, ui.html
├── data/
│   └── core.db          # SQLite baza, automatski se kreira
├── requirements.txt
├── pokreni.bat
├── README.md
└── STATE.md
```

Dodatni korijenski fajlovi: `.gitignore` i `info pocetak.txt`. Runtime podaci i folderi u `data/` nastaju tokom rada aplikacije.

## SQLite — `data/core.db`

Šema se inicijalizira u `core/database.py`. Kolone su navedene prema CREATE TABLE i migracijama u kodu.

| Tabela | Kolone |
|---|---|
| `users` | `id INTEGER PRIMARY KEY AUTOINCREMENT`; `username TEXT UNIQUE NOT NULL`; `password_hash TEXT NOT NULL`; `role TEXT NOT NULL DEFAULT 'user'`; `theme TEXT NOT NULL DEFAULT 'dark'`; `lang TEXT NOT NULL DEFAULT 'bs'`; `allowed_modules TEXT NOT NULL DEFAULT '["ai_agent"]'`; `must_change_password INTEGER NOT NULL DEFAULT 1`; `created_at DATETIME DEFAULT CURRENT_TIMESTAMP` |
| `sessions` | `token TEXT PRIMARY KEY`; `user_id INTEGER NOT NULL` (FK → `users.id`, ON DELETE CASCADE); `expires_at DATETIME NOT NULL` |
| `logs` | `id INTEGER PRIMARY KEY AUTOINCREMENT`; `module TEXT`; `action TEXT`; `status TEXT`; `output TEXT`; `created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP`; `username TEXT DEFAULT 'system'`; `device TEXT DEFAULT 'local'` |
| `vault_sources` | `id INTEGER PRIMARY KEY AUTOINCREMENT`; `name TEXT NOT NULL`; `path TEXT UNIQUE NOT NULL`; `access_mode TEXT NOT NULL DEFAULT 'all'`; `allowed_users TEXT NOT NULL DEFAULT '[]'`; `created_at DATETIME DEFAULT CURRENT_TIMESTAMP` |
| `vault_files` | `path TEXT PRIMARY KEY`; `source_id INTEGER NOT NULL`; `mtime REAL`; `ext TEXT` |
| `vault_trash` | `id INTEGER PRIMARY KEY AUTOINCREMENT`; `source_id`; `item_type` (`file`/`folder`); `name`; `original_rel_path`; `trash_rel_path`; `deleted_by`; `deleted_at`; `expires_at` |
| `vault_fts` | FTS5 virtualna tabela: `path UNINDEXED`, `source_id UNINDEXED`, `title`, `content` |
| `settings` | `key TEXT PRIMARY KEY`; `value TEXT` |

`allowed_modules` i `allowed_users` su JSON tekst. `vault_fts` je FTS5 indeks teksta; FTS5 interno kreira pomoćne shadow tabele. Baza čuva metapodatke i indeks, dok dokumenti ostaju u lokalnim/Obsidian folderima.

## API rute iz `core/main.py`

Zaštićene rute koriste aktivnu sesiju (`require_active_user`), a administrativne rute koriste `require_admin`. Prijava/odjava i javni podaci o jezicima su izuzeci.

| Metoda | Ruta | Namjena / zaštita |
|---|---|---|
| GET | `/` | Glavni GUI |
| POST | `/api/auth/login` | Prijava i kreiranje sesije |
| POST | `/api/auth/logout` | Odjava i brisanje sesije |
| GET | `/api/i18n/languages` | Dostupni jezici |
| GET | `/api/auth/me` | Trenutni korisnik; prijavljen korisnik |
| PATCH | `/api/auth/preferences` | Jezik, tema, korisničko ime/lozinka |
| GET | `/api/modules` | Moduli dostupni korisniku |
| GET | `/api/modules/{module_id}/ui` | HTML dozvoljenog modula |
| POST | `/api/modules/{module_id}/{action_id}` | Izvršavanje CLI akcije |
| GET | `/api/agent/models` | Lista lokalnih Ollama modela |
| POST | `/api/agent/chat` | Razgovor i tool calling AI Agenta |
| GET | `/api/admin/users` | Lista korisnika; admin |
| POST | `/api/admin/users` | Kreiranje korisnika; admin |
| PATCH | `/api/admin/users/{user_id}` | Izmjena korisnika; admin |
| DELETE | `/api/admin/users/{user_id}` | Brisanje korisnika; admin |
| GET | `/api/admin/logs` | Sistemski logovi; admin |
| DELETE | `/api/admin/logs` | Brisanje logova; admin |
| GET | `/api/admin/system-modules` | Pregled učitanih modula; admin |
| GET | `/api/vault/sources` | Dostupni Vault izvori; aktivni korisnik + Vault dozvola |
| POST | `/api/vault/sources` | Dodavanje izvora; admin |
| PATCH | `/api/vault/sources/{source_id}` | Izmjena izvora/ACL; admin |
| DELETE | `/api/vault/sources/{source_id}` | Uklanjanje izvora iz baze; admin, fajlovi ostaju |
| POST | `/api/vault/reindex` | Indeksiranje dozvoljenih izvora |
| GET | `/api/vault/files` | Lista indeksiranih fajlova i svih vidljivih podfoldera, uključujući prazne |
| GET | `/api/vault/trash` | Pregled Kante po izvoru, sa preostalim danima i veličinom |
| POST | `/api/vault/trash/restore` | Vraćanje na originalnu ili izabranu lokaciju; može ponovo kreirati nedostajući originalni folder |
| DELETE | `/api/vault/trash/{trash_id}` | Trajno brisanje odabrane stavke iz Kante za smeće |
| GET | `/api/vault/search` | FTS5 pretraga dozvoljenih izvora |
| GET | `/api/vault/file` | Čitanje dokumenta |
| POST | `/api/vault/file` | Kreiranje/čuvanje Markdown ili TXT fajla |
| GET | `/api/vault/templates` | Lista Markdown šablona iz `_templates/` |
| DELETE | `/api/vault/file` | Trajno brisanje fajla i njegovih DB/FTS zapisa |
| POST | `/api/vault/rename` | Preimenovanje fajla i ažuriranje DB/FTS putanje i naslova |
| POST | `/api/vault/folders` | Kreiranje podfoldera u korijenu ili unutar postojećeg foldera; aktivni korisnik + ACL + validacija relativne putanje |
| POST | `/api/vault/folders/rename` | Preimenovanje podfoldera, provjera ACL/putanje i reindeksiranje SQLite putanja |
| POST | `/api/vault/move` | Premještanje fajla ili foldera unutar istog Vault izvora; ACL, zaštita putanja, zabrana premještanja foldera u sebe/podfolder i reindeksiranje |
| GET | `/api/vault/properties` | Metapodaci fajla/foldera: puna i relativna putanja, tip, ekstenzija, veličina, vrijeme izmjene i broj fajlova/podfoldera |
| DELETE | `/api/vault/folders` | Brisanje podfoldera i sadržaja, uz uklanjanje odgovarajućih redova iz `vault_files` i `vault_fts`; korijen i `_templates` su zaštićeni |
| POST | `/api/vault/upload` | Upload dokumenata i audio/video fajlova (maks. 50 MB), opcionalni `subfolder`; indeksiranje/transkripcija u worker threadu |
| GET | `/api/vault/media` | Sigurno posluživanje audio/video fajla za HTML5 plejer; aktivni korisnik + ACL izvora |
| POST | `/api/vault/transcribe` | Ručno pokretanje/ponavljanje transkripcije audio/video fajla; aktivni korisnik + ACL izvora |
| WebSocket | `/ws` | Povezivanje i echo poruka |

## Učitani moduli i alati AI Agenta

Loader učitava omogućene module iz `modules/*/manifest.json`. Korisnik vidi samo module koji su mu dodijeljeni; AI Agent dobija samo module dostupne tom korisniku.

| Modul | GUI | Akcije/alati dostupni AI Agentu |
|---|---|---|
| `system_info` | Status Sistema | `get_stats` — CPU, RAM, disk i status Ollame |
| `ai_agent` | Chat UI, izbor modela i slanje poruka | Nema vlastitih manifest akcija |
| `admin` | Upravljanje korisnicima, logovima i modulima; admin-only | Nema manifest akcija |
| `vault` | Pretraga, pregled, Markdown/TXT uređivanje, audio/video plejer, transkripti, upload, šabloni i izvori | `search`, `read_note`, `list_templates`, `create_note`, `reindex`, `transcribe` |

Vault CLI primjenjuje ACL izvora na osnovu identiteta korisnika koji je pokrenuo agenta. Administracija je admin-only i nema izložene CLI akcije.

## Vault — navigacija i prikaz dokumenata

- Lijevi panel prikazuje fajlove kao hijerarhijsko stablo: folderi imaju strelicu, inline SVG ikonicu i broj fajlova/podfajlova. API vraća i sve vidljive podfoldere, uključujući prazne; skriveni/system folderi (npr. `.obsidian` i `.git`) se izostavljaju.
- Dugme **Novi folder** otvara modal sa izborom roditeljskog foldera i nazivom novog podfoldera; moguće je kreirati folder na bilo kojem nivou.
- Desni klik na folder prikazuje kontekstni meni sa opcijama Novi folder, Upload file, Otvori, Preimenuj, Premjesti, Obriši i Svojstva; meni fajla zadržava Otvori, Preimenuj, Premjesti, Obriši i Svojstva. Otvaranje fajla prikazuje ga u desnom panelu, a otvaranje foldera širi/sklapa stablo. Ponovna transkripcija ostaje isključivo u desnom panelu.
- Preimenovanje foldera ažurira putanje u SQLite indeksu reindeksiranjem; brisanje uklanja fajlove sa diska i njihove FTS/metadata zapise. Korijen izvora i sistemski `_templates` nisu dostupni za brisanje.
- Upload se pokreće kroz modal: izbor korijena ili postojećeg/novog podfoldera, odabir fajla i status uploada/Whisper transkripcije.
- Folderi se pojedinačno sklapaju/otvaraju; dugmad **Raširi sve** i **Skupi sve** kontrolišu cijelo stablo.
- Otvoreni folderi se pamte u JavaScript `Set` objektu tokom sesije i ostaju otvoreni/zatvoreni nakon osvježavanja liste poslije snimanja ili preimenovanja.
- Dok je pretraga aktivna, lijevi panel prikazuje direktne rezultate sa putanjom dokumenta, umjesto hijerarhijskog stabla.
- Dokumenti se otvaraju u **Pregled (read-only)** režimu. Markdown (`.md`) prikazuje formatirani Markdown, a TXT/PDF/DOCX/XLSX tekstualni sadržaj.
- Za uređive `.md` i `.txt` dokumente dugme **Uredi** prebacuje u režim izmjena. Textarea i dugme **Sačuvaj** se prikazuju; Markdown alatna traka dostupna je samo za `.md`.
- **Pregled / otkaži izmjene** odbacuje nespremljene izmjene i vraća read-only prikaz. `Ctrl+S` / `Cmd+S` snima samo u režimu uređivanja; nakon snimanja dokument se ponovo otvara u pregledu.
- Stablo, kontrole i ikone koriste Vanilla JavaScript, inline SVG i zajedničke Dark/Light CSS varijable bez vanjskih frontend biblioteka.

## Vault — audio/video i lokalna transkripcija (Faza 3B)

- Podržani media formati: audio `.mp3`, `.wav`, `.m4a`, `.ogg`, `.flac`; video `.mp4`, `.mkv`, `.webm`. Postojeći dokumentni formati ostaju podržani.
- Audio/video fajlovi se indeksiraju transkripcijom govora; tekst se čuva u `vault_fts.content`, dok `vault_files` čuva putanju, izvor, mtime i ekstenziju.
- Indeksiranje koristi mtime keširanje. Ručna CLI/API akcija `transcribe` namjerno zaobilazi keš i ponavlja transkripciju.
- `faster-whisper` se učitava lazy. Model je `SENNA_WHISPER_MODEL` ili podrazumijevani `small`; automatski detektuje jezik, koristi `beam_size=5` i `vad_filter=True`.
- PyAV 19+ kompatibilno dekodiranje koristi `av.open(file_path)` bez argumenta `metadata_errors`, prvi audio stream i `AudioResampler(format="fltp", layout="mono", rate=16000)`. Dobijeni mono `numpy.float32` niz direktno se šalje modelu; nepostojeći audio stream i greške dekodiranja vraćaju čitljivu poruku.
- CUDA se provjerava preko `ctranslate2.get_cuda_device_count()`: CUDA koristi `device="cuda"` / `compute_type="float16"`; CPU fallback koristi `device="cpu"` / `compute_type="int8"`.
- Segmenti transkripta se čuvaju sa vremenskim oznakama `[MM:SS]`. Nedostajuća biblioteka ili greška na pojedinačnom fajlu upisuje jasnu poruku u FTS sadržaj i server log; ostali fajlovi nastavljaju indeksiranje.
- Vault GUI prikazuje oznake AUD/VID u stablu, HTML5 audio/video kontrole, transkript dohvaćen preko `GET /api/vault/file` i kontrolu za ponovnu transkripciju kada je transkript prazan/nedostupan. Media fajl se servira kroz ACL-zaštićenu `/api/vault/media` rutu.
- Audio/video prikaz se aktivira prema ekstenziji fajla (uključujući fallback iz putanje), eksplicitno otkriva glavni preview kontejner i koristi URL sa `encodeURIComponent(path)`.
- Podfolderi se kreiraju kroz ACL-zaštićeni `POST /api/vault/folders`; modal bira roditeljski folder iz korijena i svih postojećih podfoldera. Upload prima opcionalni multipart `subfolder` i snima/indeksira fajl u odabranom folderu.
- Premještanje kroz `POST /api/vault/move` radi unutar jednog izvora, provjerava ACL i putanje, odbija kolizije i zabranjuje premještanje korijena, `_templates` i foldera u vlastito stablo. Nakon premještanja radi se reindeksiranje izvora.
- Svojstva kroz `GET /api/vault/properties` prikazuju ime, tip, punu/relativnu putanju, ekstenziju, veličinu i vrijeme izmjene; za foldere dodatno broj fajlova i podfoldera.
- CLI akcija `vault__transcribe(file_path)` dostupna je AI Agentu; `POST /api/vault/transcribe` koristi `asyncio.to_thread` da ne blokira event loop.

## Tehnička pravila projekta

- **Vault editor:** akcije Sačuvaj, Preimenuj i Obriši koriste kompaktna inline SVG icon-only dugmad (36×36 px), sa prevedenim `title` tooltipom i `aria-label`; boje se oslanjaju na zajedničke Dark/Light CSS varijable.
- **Markdown alatna traka:** prikazuje se pri uređivanju `.md` i `.txt` fajlova; nudi naslove H1–H3, bold/italic, liste, task checkbox, web/Obsidian linkove, kod, citat i horizontalnu liniju. Pregled/Pisanje prikazuje osnovni Markdown render (naslovi, naglašavanje, liste/task checkboxovi, linkovi, kod blokovi i citati); HTML tekst se escape-a, a linkovi su ograničeni na `http(s)` i `mailto`.
- **Vault prečice:** `Ctrl+S` / `Cmd+S` sprema fajl bez browser Save dijaloga; `Ctrl+B` podebljava, a `Ctrl+I` primjenjuje kurziv.

- **Windows kompatibilnost:** CLI pozivi se izvršavaju kroz `subprocess.run` unutar `asyncio.to_thread`; ovaj obrazac ne uklanjati.
- **Frontend:** čisti HTML, CSS i Vanilla JavaScript; bez React/Vue/jQuery, vanjskih CDN-ova i vanjskih frontend biblioteka.
- **Bez browser dijaloga:** UI koristi vlastite modalne prozore i toast/status poruke; ne koristiti `window.prompt`, `window.confirm` ni `window.alert`.
- **Dark/Light:** koristiti zajedničke CSS varijable iz `gui/style.css`: `--bg`, `--panel`, `--raised`, `--border`, `--text`, `--muted`, `--accent`, `--accent2`, `--danger`, `--input`, `--shadow`. Light override je `:root[data-theme="light"]`.
- **i18n:** prevodi su u `gui/i18n/bs.json`, `en.json`, `fr.json`; UI labele trebaju koristiti prevodne ključeve.
- **Modul ugovor:** `manifest.json`, `cli_args_template` i `expose_to_agent` su ugovor loadera, runnera i agenta; ne mijenjati format bez planirane migracije.
- **Core granice:** `core/llm_router.py` je LLM/Ollama sloj, `core/runner.py` CLI runner/logovanje; izmjene ovih fajlova su izvan opsega zadatka.
- **Vault sigurnost:** sve Vault rute traže aktivnog korisnika i Vault dozvolu; fajl operacije provjeravaju da putanja pripada izvoru kojem korisnik ima pristup.
- **Zavisnosti:** koristiti postojeći `requirements.txt`; bez nepotrebnih novih Python paketa.

## Trenutne funkcionalne granice

- Podržani formati: `.md`, `.txt`, `.pdf`, `.docx`, `.xlsx`, `.mp3`, `.wav`, `.m4a`, `.ogg`, `.flac`, `.mp4`, `.mkv`, `.webm`; uređivanje je omogućeno za Markdown i TXT, a audio/video imaju lokalnu transkripciju i HTML5 plejer.
- Kontekstni meni je standardizovan za fajlove i foldere: Open, Rename, Move, Delete i Properties, sa i18n prevodima u bs/en/fr.
- AI Agent koristi lokalni Ollama servis; dostupni modeli zavise od lokalne instalacije.
- `data/core.db` i sadržaj Vault foldera su runtime podaci, ne izvorni fajlovi aplikacije.


## Vault — Kanta za smeće

- Brisanje fajla ili foldera premješta stavku u skriveni `<source_root>/.trash/` umjesto trajnog brisanja. Zapis se čuva u `vault_trash` sa originalnom i trash putanjom, korisnikom koji je obrisao stavku i istekom nakon 30 dana.
- `cleanup_expired_trash()` u `modules/vault/cli.py` čisti istekle stavke pri pokretanju aplikacije, pri otvaranju Kante i prije CLI reindeksiranja. `.trash` je izuzet iz indeksiranja preko `modules/vault/service.py` (`IGNORED_DIRS`).
- Kanta prikazuje obrisane fajlove/foldere, originalnu lokaciju i preostale dane. Desni klik nudi Restore, Cut, Delete i Properties. Cut se završava sa Paste here na Rootu ili odabranom folderu.
- Vraćanje na originalnu lokaciju traži izbor ako roditeljski folder nedostaje; korisnik može kreirati originalnu putanju ili izabrati drugi postojeći folder. Uspješno vraćanje briše zapis iz `vault_trash` i reindeksira izvor.
- Brisanje nepraznog foldera prikazuje broj fajlova i podfoldera koji se premještaju u Kantu. Root kontekstni meni nudi New folder, New note, Upload file i Paste here. Premještanje u root koristi vrijednost `/` bez HTML `required` validacije.

## Vault — Windows CUDA i pouzdanost transkripcije

- Na Windowsu `modules/vault/service.py` prije importa `faster-whisper` / `ctranslate2` registruje postojeće `nvidia/cublas/bin`, `nvidia/cudnn/bin` i `nvidia/cuda_runtime/bin` direktorije preko `os.add_dll_directory()` i `PATH`. DLL handle-i se čuvaju tokom rada procesa.
- Whisper prvo pokušava CUDA (`float16`); neuspjeh pri učitavanju ili izvršavanju CUDA modela automatski ponavlja transkripciju na CPU (`int8`). CLI i API koriste zajedničku implementaciju.
- `POST /api/vault/transcribe` izvršava posao u `asyncio.to_thread` i vraća završni `status: error` sa porukom i sadržajem greške za neočekivane izuzetke, umjesto da zahtjev ostane bez konačnog odgovora.
- Dugme **Nova bilješka** i ostali modalni ulazi odbacuju event objekte kao vrijednosti foldera; click callback-i za novu bilješku i upload eksplicitno šalju prazan string.

## Vault — sinhronizovani audio/video transkript

- `vault_files.transcript_segments` čuva JSON listu vremenskih segmenata (`start`, `end`, `text`); `core/database.py` dodaje kolonu postojećim bazama sigurnom migracijom provjerom `PRAGMA table_info`.
- Transkripcija koristi `faster-whisper` sa `vad_filter=True`; čisti spojeni tekst ostaje u `vault_fts` za FTS5 pretragu, dok CLI JSON i API detalji fajla vraćaju i segmente. Stariji zapisi bez vremenskih oznaka vraćaju praznu listu.
- Audio/video pregled prikazuje vremenski označene interaktivne redove, prati aktivni segment tokom reprodukcije i seek-a, automatski skroluje unutar transkript panela, pauzira praćenje na 4 sekunde nakon ručnog skrolovanja i omogućava klik na red za skok/reprodukciju.
- Stariji transkripti bez segmenata zadržavaju običan tekstualni prikaz i objašnjenje da ponovna transkripcija generiše sinhronizovani prikaz.


## Vault — UX dorade (decembar 2026)

- Kanta za smeće je odvojena na dnu lijevog panela, sa gornjom razdjelnom linijom, razmakom, hover stanjem i inline SVG ikonicom koja prati boju teksta teme. Desni klik na područje Kante ne otvara meni stabla.
- Desni klik na folder u stablu nudi **Upload file** odmah ispod **New folder**; modal automatski bira taj folder kao cilj.
- Modal **Upload fajla** prikazuje progres slanja preko `XMLHttpRequest.upload.onprogress`, status slanja i faze indeksiranja/obrade. Tokom slanja su dugmad **Pokreni upload** i **Odustani** onemogućena; nakon uspjeha prikazuje se kratko **Gotovo!**, modal se zatvara i stablo osvježava.
- Frontend implementacija koristi postojeće CSS varijable teme i Vanilla JavaScript, bez vanjskih biblioteka.
