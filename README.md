# ADÓ & Kontrolling Agent — Magyar és EU-s Adó- és Kontrolling-figyelő

Az **ADÓ Agent** egy **Windowsra (.exe)**, **macOS-re (.app + CLI)** és **csoportos webes szerverre** lefordítható/telepíthető alkalmazás, amely két beépített modullal (**Adó Agent** és **Kontrolling Agent**) figyeli és egy helyre gyűjti a magyar és európai uniós adózási, számviteli, IFRS, ESG, munkaügyi és makrogazdasági jogszabályokat, törvényjavaslatokat és változásokat.

Link: https://ado-agent-csoport.fly.dev/

---

## Figyelt témakörök

Minden találatot automatikusan pontoz, modulonként kategorizál és kiemeli az egyező kulcsszavakat:

### Adó Agent (`/ado`)
- **Robin Hood adó & Extraprofitadó** (`energiaellátók jövedelemadója`, `2008. évi LXVII. tv.`, `extraprofitadó`, `különadó`, `pótadó`, `bányajáradék`, `szolidaritási hozzájárulás`, `windfall tax`)
- **Személyi jövedelemadó (SZJA)** (`SZJA tv.`, `családi kedvezmény`, `cafeteria`, `béren kívüli juttatás`, `átalányadózás`, `TBSZ`, `osztalék`)
- **Visszatérítendő / Levonható ÁFA** (`visszatérítendő áfa`, `áfa-visszatérítés`, `áfa-visszaigénylés`, `levonható áfa`, `adólevonási jog`, `külföldi ÁFA-visszatérítés`, `VAT refund`)
- **Vissza nem térítendő / Nem levonható ÁFA** (`vissza nem térítendő áfa`, `nem levonható áfa`, `levonási tilalom`, `tárgyi/alanyi adómentesség`, `arányosítás`, `non-deductible VAT`)
- **ÁFA általános / eÁFA / ViDA** (`áfatörvény`, `online számla`, `eÁFA`, `fordított adózás`, `EU ViDA`)
- **Általános és egyéb adózás** (`TAO`, `KIVA`, `KATA`, `HIPA`, `Art.`, `szocho`, `jövedéki adó`, `tranzakciós illeték`, `globális minimumadó`, `EPR`)
- **EU Adójavaslatok & Irányelvek** (`COM` javaslatok, `Tanácsi irányelvek`, `DAC7/8/9`, `BEFIT`, `CBAM`, `Pillar Two`)

### Kontrolling Agent (`/kontrolling`)
- **Számvitel & Beszámolás (Szt.)** (`2000. évi C. tv.`, `mérleg`, `eredménykimutatás`, `értékcsökkenés`, `céltartalék`, `konszolidált beszámoló`, `könyvvizsgálat`)
- **IFRS & EU Számvitel** (`IFRS`, `IAS`, `IFRS 15/16/17/18`, `EFRAG`, `ESMA`, `fair value`)
- **ESG & Fenntarthatóság (CSRD / ESRS)** (`2023. évi CVIII. tv.`, `ESG`, `CSRD`, `ESRS`, `CSDDD`, `EU Taxonómia`, `CBAM`, `Scope 1/2/3`)
- **Bér, Munkaügy & Költséggazdálkodás** (`2012. évi I. tv.` Mt., `minimálbér`, `garantált bérminimum`, `cafeteria`, `munkaidőkeret`, `bérköltség`)
- **Makrogazdaság, Kamat & Statisztika** (`MNB alapkamat`, `késedelmi kamat`, `infláció`, `CPI`, `KSH átlagkereset`, `árfolyam`)
- **Árszabályozás, Támogatás & Transzferár** (`transzferár`, `APA`, `támogatás elszámolása`, `közbeszerzés`, `árstop`)

- **+ Egyéni kulcsszavak**: mindkét modulhoz független saját kulcsszólista vehető fel a Beállítások ablakból.

---

## Figyelt források

| Forrás | Modul | Terület | Mit figyel? |
|---|---|---|---|
| **Országgyűlés** (`parlament.hu`) | Adó + Kontrolling | HU | Benyújtott törvényjavaslatok (`T/` irományok, `T-módosítók`), bizottsági anyagok |
| **Kormány.hu** (`kormany.hu`) | Adó + Kontrolling | HU | Társadalmi egyeztetésre bocsátott tervezetek, dokumentumtár, minisztériumi hírek |
| **Netjogtár** (`net.jogtar.hu`) | Adó + Kontrolling | HU | Jogszabályváltozások és főbb törvények (Áfa, SZJA, Robin Hood, TAO, Art., Gjt., Htv., Vht., Szt., Mt., ESG tv.) |
| **Új Jogtár** (`uj.jogtar.hu`) | Adó + Kontrolling | HU | Gyors kereső és időgép: jövőbeli és korábbi (visszamenőleges) hatályos időállapotok |
| **Nemzeti Jogszabálytár** (`njt.jog.gov.hu`) | Adó + Kontrolling | HU | Hivatalos jogszabálytár kulcstörvény-figyelő (`njt.hu` tartalékkal) |
| **NAV** (`nav.gov.hu`) | Adó | HU | Hivatalos adóhatósági hírek, jogszabályváltozások, RSS |
| **Magyar Közlöny** (`magyarkozlony.hu`) | Adó + Kontrolling | HU | Friss közlöny számok, kihirdetett jogszabályok és `T/` módosító tervezetek |
| **EUR-Lex / DG TAXUD / EP** (`eur-lex.europa.eu`) | Adó + Kontrolling | EU | EU-s COM törvényjavaslatok, irányelvek, IFRS/CSRD szabályozás |
| **KSH** (`ksh.hu`) | Kontrolling | HU | Gyorstájékoztatók, infláció, átlagkereset, gazdasági statisztikák |
| **MNB** (`mnb.hu`) | Kontrolling | HU | Jegybanki alapkamat, monetáris döntések, statisztikák és közlemények |
| **MKVK** (`mkvk.hu`) | Kontrolling | HU | Magyar Könyvvizsgálói Kamara hírei, számviteli/IFRS/ESG szakmai anyagok |
| *Opcionális:* `adozona.hu`, `ado.hu` | Adó | HU | A „Források” menüben 1 kattintással bekapcsolhatóak, + saját RSS/web URL is felvehető |

---

## Környezeti változók (Web / Csoportos mód)

- `ADO_AUTH_ENABLED=1`: Bejelentkezés és jogosultságkezelés (RBAC) bekapcsolása.
- `ADO_USERS`: Kezdeti felhasználók, pontosvesszővel elválasztva (`felhasznalo:jelszo:Megjelenített Név:admin|user:ado,kontrolling:email@ceg.hu`). A modul-lista vesszős, az e-mail cím opcionális. Meglévő adatbázis-felhasználókat nem ír felül.
  - Példa: `ADO_USERS="balint:Titok123:Papp Bálint:admin:ado,kontrolling:balint@ceg.hu;anna:Titok456:Kiss Anna:user:ado:anna@ceg.hu"`
- `ADO_SECRET_KEY`: Titkos kulcs a munkamenet-sütikhez (hiányában a `/data/.secret_key` fájlban tárolódik).
- `ADO_SESSION_DAYS`: Munkamenet élettartama napokban (alapértelmezett: `7`).
- `ADO_MAX_WORKERS`: Párhuzamos lekérdező szálak száma (kisebb memóriás konténereken pl. `3`; mindig felülírja a `config.json` értékét).
- `ADO_DEFAULT_AUTO_SCAN_MINUTES`: Automatikus háttérellenőrzési időköz percben (pl. `360`).
- `ADO_COOKIE_SECURE=1`, `ADO_WEB_MODE=1`: HTTPS süti és webes szerver mód.
- Értesítések (alapértelmezésben kikapcsolva; adminisztrátor által a Beállítások ablakból is kezelhetők):
  - `ADO_NOTIFICATIONS_ENABLED=1`
  - `ADO_WEBHOOK_URL` (MS Teams / Slack / JSON webhook)
  - `ADO_SMTP_HOST`, `ADO_SMTP_PORT` (`587`), `ADO_SMTP_USER`, `ADO_SMTP_PASS`, `ADO_SMTP_FROM`, `ADO_NOTIFY_EMAILS`
  - Az automatikus küldés csak akkor indul, ha ellenőrzés talál új T/ javaslatot vagy a `notify_min_relevance` (alapból `12`) feletti új/frissült tételt. Az admin Beállítások ablakában: a **📨 Teszt értesítés küldése** elmenti a beállításokat és teszt üzenetet küld; a **📬 Összefoglaló küldése most** az éles összefoglalót küldi egy kattintással a legrelevánsabb friss tételekből (utolsó 90 nap, max. 12 tétel).
  - **Modul szerinti címzés (2026-12):** a levél mindenkit csak a saját területéről értesít. A **Csoport** ablakban megadott e-mail címre megy a személyre szabott összefoglaló: Adóhoz rendelt kolléga → csak adós tételek, kontrollingos → csak kontrolling, admin → a bejelölt modulok (jellemzően mindkettő). A Beállításokban megadott **csapatpostafiók** minden modult megkap. A több modulhoz tartozó tétel minden érintett címzettnél megjelenik. A megjegyzés-értesítők is csak az érintett modul jogosultjaihoz mennek.
  - **EU / nemzetközi javaslatok külön kezelése (2026-12):** az EU-s (EUR-Lex, Európai Bizottság, Európai Parlament) javaslatok **soha nem generálnak önálló levelet** – csak a már amúgy is kimenő összefoglaló alján jelennek meg, külön, visszafogott blokkban. Ha egy ellenőrzés *csak* EU-s újdonságot talál, a rendszer csendben marad. Beállítások: EU be/ki, mód (`off` / `summary` rövid blokk / `full` teljes kártya), külön EU minimum relevancia (alapból `20`, a magyar küszöbtől függetlenül) és `notify_eu_max_per_mail` (alapból `3`; a többi „… és további N EU javaslat”).
  - **Napi e-mail limit (2026-12):** `notify_max_emails_per_day` – a kimenő **levelek** száma naponta (0 = korlátlan). A számláló atomikusan, SQLite-ban vezetett (`notification_email_log`), így párhuzamos ellenőrzések sem léphetik túl; sikertelen SMTP-küldés esetén a lefoglalt hely visszajár. Ha egy körben nem fér bele minden címzett-csoport, a maradék a következő körre marad.
  - **Tételszám életciklus (2026-12):** az „Összes találat” KPI a tárban őrzött **egyedi** tételeket mutatja. Két mechanizmus tartja karban:
    - **Duplikáció-szűrés:** a mentés forráson belüli tartalom-kulccsal (cím + hivatkozás) dolgozik, így ha ugyanaz a jogszabály más URL-en / tükörből jön (pl. `njt.jog.gov.hu` + `njt.hu`), nem nő a szám. A tükrök kiszűrése már a beolvasásnál megtörténik. Két különböző forrás (pl. njt és netjogtar) szándékosan külön tétel marad, hogy a forrás-szűrés működjön.
    - **Megőrzési idő (`retention_days`):** ennyi nap után a nem látott tételek törlődnek (0 = soha). A **könyvjelzőzettek** és a **megjegyzésesek** mindig megmaradnak.
    - **Kézi takarítás:** Beállítások → „🧹 Duplikátumok összevonása” (`POST /api/maintenance/compact`), illetve induláskor automatikusan lefut. A régi, duplikált tár (pl. 581 sor) így lefelé is tud menni.
  - **Megjelenés (2026-12):** a HTML levél a webes felület színvilágát használja – Adó = zöld, Kontrolling = kék/indigo, admin (mindkét modul) nézetben zöld→kék színátmenetes fejlécsáv, kártyás tétellistával, kiemelt állapotjelvényekkel (ÚJ T/ JAVASLAT / ÚJ / FRISSÜLT) és statisztika-blokkal. A szöveges (plain) alternatíva is tagolt marad.

---

## Letöltés és futtatás (Windows & Mac)

### 1. Előre fordított futtatható fájlok (GitHub Actions / Releases)

A `.github/workflows/build.yml` workflow minden feltöltéskor automatikusan lefordítja:
- **Windows:** `ADO-Agent-windows-x64.exe` (duplakattintásra elindul és megnyitja a böngészőben az irányítópultot)
- **macOS:** `ADO-Agent-macos.zip` (benne az `ADO-Agent.app` és a terminálos `ado-agent-cli`)
- **Linux:** `ADO-Agent-linux-x64`

> **Megjegyzés macOS esetén:** Mivel a közösségi/GitHub build nem rendelkezik fizetős Apple Developer tanúsítvánnyal, első indításkor a Gatekeeper figyelmeztethet: jobb klikk az `ADO-Agent.app`-ra → **Megnyitás** (vagy `xattr -cr ADO-Agent.app`).

### 2. Futtatás forráskódból (Fejlesztői mód)

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt

# Asztali webes felület indítása (automatikusan megnyitja a böngészőt):
python -m ado_agent

# Parancssori ellenőrzés és Excel export:
python -m ado_agent --scan --export jelentes.xlsx
```

### 3. Saját .exe / .app fordítása lokálisan

```bash
pip install -r requirements-dev.txt
python scripts/build_executable.py
```

A kész futtatható fájl a `release_artifacts/` mappába kerül.

---

## Főbb funkciók

- **Újdonság- és változásfigyelés (SQLite):** megjegyzi a korábbi ellenőrzéseket, így jelzi, mi az **ÚJ** vagy **FRISSÜLT**.
- **Fals-pozitív szűrés:** a magyar ragozott szavakra (`adózás`, `adótörvény`, `áfát`, `szja-ból`) illeszkedik, de kiszűri az olyan szavakat, mint az *eladó*, *kiadó*, *előadó*, *híradó*, valamint megkülönbözteti a *vissza nem térítendő támogatást* a *vissza nem térítendő ÁFA*-tól.
- **Exportálás:** egy kattintással formázott **Excel (`.xlsx`)**, magyar Excel-kompatibilis **CSV (`UTF-8 BOM`)**, **HTML riport**, **Markdown** vagy **JSON**.
- **Könyvjelzők, jegyzetek és megjegyzés-értesítő:** a fontos törvényjavaslatok megcsillagozhatók, a csapatmegjegyzések új elemeiről pedig a felső **Megjegyzések** menüpont piros jelvénnyel értesít.
- **Időállapotok & T-módosítók:** jelzi a múltbeli (visszamenőleges) és jövőbeli hatálybalépési dátumokat (`uj.jogtar.hu`, `net.jogtar.hu`), valamint a `T/` és `T-módosító` parlamenti/közlönyös tervezeteket.
- **Adatmentés helye:** Windows alatt `%LOCALAPPDATA%\ADO-Agent`, macOS alatt `~/Library/Application Support/ADO-Agent`.
