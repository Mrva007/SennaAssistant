# SennaAssistant

Lokalni, lagani i modularni lični AI asistent dizajniran po arhitekturi **"Thin Core, fat satellites"** (minimalno centralno jezgro + potpuno nezavisni CLI satelit moduli).

## Arhitektura sistema

- **Core (`core/`):** Minimalni FastAPI + Uvicorn server sa SQLite bazom (`WAL` režim), dinamičkim učitavanjem modula putem `manifest.json`, CLI izvršavanjem akcija i lokalnim LLM/Agent ruterom povezanim na Ollama (`localhost:11434`).
- **Satelit moduli (`modules/`):** Svaki modul je samostalna cjelina sa sopstvenim `manifest.json` fajlom, `cli.py` skriptom (koju može pozivati i GUI i AI Agent kroz Function Calling) i opcionim `ui.html` prikazom.
- **Korisnički interfejs (`gui/`):** Lagani tamni/svijetli Web GUI (HTML/CSS/Vanilla JS) bez teških eksternih frameworka.

## Trenutni status razvoja

- [x] **Faza 1 — Jezgro i prvi modul:** FastAPI Core, SQLite WAL baza, dinamički loader modula, Web GUI i `system_info` modul (CPU, RAM, disk, lista Ollama modela).
- [x] **Faza 2 — AI Agent i Function Calling:** `llm_router.py`, `agent.py` petlja za automatsko pozivanje CLI alata iz modula i `ai_agent` chat interfejs.
- [x] **Faza 2.5 — Temelji interfejsa i sigurnost:** Login ekran, `admin` / `user` uloge, obavezna promjena početne lozinke, aktivne sesije, zaseban modul Administracija, kompaktni korisnički profil, Dark/Light tema i dinamički JSON multi-jezik (`BS`, `EN`, `FR`).
- [ ] **Faza 3 — Biblioteka znanja:** Integracija Obsidian bilješki i SQLite FTS5 indeksiranje PDF, Word i Excel dokumenata.
- [ ] **Faza 4+ — Dodatni sateliti:** YouTube downloader, Kuharica, OBD auto dijagnostika, porodično dijeljenje lokacije i glasovne komande (Whisper).

## Struktura projekta

```text
SennaAssistant/
├── core/
│   ├── main.py          # FastAPI rute i WebSocket
│   ├── database.py      # SQLite konekcija (WAL mode)
│   ├── loader.py        # Učitavanje modula iz manifest.json
│   ├── runner.py        # Izvršavanje CLI akcija modula (Windows/Linux kompatibilno)
│   ├── llm_router.py    # Komunikacija sa lokalnom Olamom
│   └── agent.py         # Tool-calling petlja za AI agenta
├── gui/
│   ├── index.html
│   ├── style.css
│   └── app.js
├── modules/
│   ├── admin/           # Administracija korisnika, logova i modula (admin-only)
│   │   ├── manifest.json
│   │   └── ui.html
│   ├── ai_agent/        # Chat interfejs i izbor lokalnih modela
│   └── system_info/     # Sistemske informacije i status Olame
└── pokreni.bat          # Brzo lokalno pokretanje na Windowsu
```


## Korisnički računi i administracija

- Početni administratorski račun na novoj instalaciji je `admin / admin123`; prva prijava obavezno vodi na promjenu lozinke.
- Svaki novokreirani račun mora promijeniti početnu lozinku prije pristupa modulima, agentu ili administraciji.
- Administracija je izdvojena u `modules/admin/`; modul je dostupan samo korisnicima s ulogom `admin` i sadrži tabove za korisnike/dozvole, sistemske logove i pregled registrovanih modula.
- Admin API omogućava pregled zadnjih logova, brisanje logova i pregled učitanih modula.
- Profil u gornjoj traci sadrži samo lične postavke: jezik, temu, promjenu vlastite lozinke i odjavu.
- Postojeće SQLite baze dobijaju novu kolonu migracijom. Postojeći računi se ne prisiljavaju automatski na promjenu lozinke; novo kreirani računi i resetovane lozinke zahtijevaju promjenu.
