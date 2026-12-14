# Plan: DI Quality jako aplikacja suity — usługa i strona

Stan: 2026-12-14, szkic do przyjęcia przez właściciela. Rekomendacje Q-1…Q-3 przyjęte tego samego dnia, Q-4…Q-7
czekają (pkt 10). Repozytoria: dbqm45/qa-platform (polecenie `qa`), nowe dbqm45/di-quality (usługa), dbqm45/di-identity,
dbqm45/di-deploy, dbqm45/di-contract.

## 1. Problem

DI Quality jest w suicie jako polecenie: `qa` uruchamia scenariusze lokalnie albo w CI, wysyła wynik do DI Decision
(`tests.completed`), loguje osobę przez DI Identity (`qa login`) i czyta historyjki z DI Definition (`qa story show`).
Nie ma jednak miejsca, w którym wynik żyje dłużej niż jeden przebieg:

- raport `report.html` leży w `.qa/executions/<id>/` jednego checkoutu albo w artefakcie CI, który GitHub usuwa po
  czasie retencji; `report_url` w `tests.completed` istnieje tylko wtedy, gdy zespół sam gdzieś publikuje
  `.qa/executions` (`QA_REPORT_BASE_URL`), więc link z bramki w DI Decision zwykle nie prowadzi nigdzie;
- w przełączniku aplikacji suity DI Quality nie ma adresu (brak `APP_URL_DI_QUALITY`), a w konsoli administracyjnej
  nie ma czego otworzyć;
- nie ma historii przebiegów projektu ani widoku „które kryteria historyjki mają test i jaki był ostatni wynik”.

Plan budowy suity (dbqm45/pdi `docs/plan-budowy-suity.md`, pytanie 7) przyjął DI Quality „jako produkt, z jednym
połączeniem na start; usługa centralna później”, a stan z 2026-12-07 mówi „usługa centralna i UI dopiero po lokalnym
przepływie”. Lokalny przepływ jest gotowy (wysyłka do pdi, logowanie, JUnit i tagi AC, odczyt historyjki), więc
właściciel zdecydował 2026-12-14: włączamy DI Quality do suity jako aplikację z usługą i stroną.

Cel: przebieg z CI trafia do usługi DI Quality na serwerze suity, osoba z organizacji widzi go po zalogowaniu przez
suitę, a link z bramki w DI Decision otwiera raport.

## 2. Co już jest (fakty)

| Element | Gdzie | Co daje |
|---|---|---|
| Klient OIDC `di-quality` z rolami `viewer`, `editor`, `admin` | di-identity `keycloak/suite.json`; poufny klient na produkt, przekierowania z `REDIRECT_DI_QUALITY` (`configure.ts`) | logowanie w przeglądarce i role w organizacji bez nowego klienta |
| Publiczny klient `di-quality-cli` (device grant) | di-identity `publicClients` | `qa login` na komputerze osoby |
| Przełącznik aplikacji | di-identity `src/admin/apps.ts`: adres z `APP_URL_<KLIENT>`; kontrakt 0.38.0 `applications.schema.json` | kafelek DI Quality dostaje adres, gdy w `env/identity.env` jest `APP_URL_DI_QUALITY` |
| Pakiet „Quality gate” | di-identity `src/admin/packages.ts` | DI Quality i DI Decision włączane razem w organizacji |
| Szablon usługi | dbqm45/di-service-template: TypeScript + Fastify + Postgres (DA4), `requireIdentity`/`requireRoleIn`, migracje, CI, wydania z tagiem i obrazem | szkielet nowej usługi z tym, co wspólne |
| Logowanie w przeglądarce | konsola DI Identity (`src/admin/routes.ts`): code flow z PKCE, sesja w ciasteczku | wzorzec, którego szablon nie ma („logowanie w przeglądarce dochodzi w usłudze, która ma UI”) |
| Wygląd suity | di-contract `design/` (tokeny, `dis-*`, znaki aplikacji, w tym `di-quality.svg`), przypinany kopią | strona w wyglądzie suity, CSP `style-src 'self'` |
| Tokeny wysyłki | DI Release: tokeny źródeł flag i usługi (SHA-256 w bazie, pokazywane raz, wygasają, limiter) | wzorzec tokenu projektu do wysyłki z CI |
| Przebieg | `.qa/executions/<id>/`: `results.json` (`schema_version: 1`, `ExecutionReport`), `report.html` (jeden plik, styl w `<style>`, bez skryptów, dowody linkowane względnie), opcjonalnie JUnit (`--junit`) | to, co usługa przyjmuje |
| Link z bramki | `tests.completed.report_url` = `<QA_REPORT_BASE_URL>/<id>/report.html`; pdi pokazuje go przy wyniku | usługa staje się tym adresem |
| Serwer suity | di-deploy: jeden Postgres z rolą na aplikację (`postgres/` init), Caddy z blokiem `handle` na domenę, tag obrazu w `env.example/root.env`, workflow Deploy z akceptacją `prod` | jak każda inna aplikacja |

## 3. Zakres pierwszej wersji

W zakresie:

1. **Strona DI Quality** pod `QUALITY_DOMAIN`: logowanie przez suitę, menu suity (`dis-shell`), przełącznik aplikacji,
   projekty organizacji, lista przebiegów projektu, przebieg (podsumowanie, przypadki, błędy, link do raportu),
   podgląd `report.html`.
2. **Wysyłka z CI**: `qa test` i `qa rerun` wysyłają przebieg do usługi, gdy ustawione są `QA_QUALITY_URL` i
   `QA_QUALITY_TOKEN` (jak wysyłka do pdi: opt-in, `--no-upload`); `qa execution upload <id>` wysyła zapisany.
   Akcja `qa-test` dostaje te dwa wejścia.
3. **Link z bramki**: przy skonfigurowanej usłudze `report_url` w `tests.completed` wskazuje przebieg w usłudze
   (`QA_REPORT_BASE_URL` przestaje być potrzebne).
4. **Pokrycie kryteriów** (krok Q4): widok historyjki — kryteria `AC-n` z DI Definition i ostatni wynik testów, które
   je nazywają (tagi `@KLUCZ:AC-n`, ślad z D1).

Poza zakresem pierwszej wersji (pkt 9): uruchamianie testów przez usługę, dowody (zrzuty, wideo, ślady Playwrighta),
logowanie CI bez tokenu (OIDC GitHub), edycja scenariuszy w przeglądarce, blokowanie bramki wynikiem.

## 4. Architektura

```
CI projektu ── qa test --junit ... ──┬─▶ pdi  (tests.completed, report_url → usługa)
                                     └─▶ DI Quality  POST /api/v1/executions  (token projektu)
osoba ── przeglądarka ── DI Quality (QUALITY_DOMAIN) ── logowanie przez DI Identity (klient di-quality)
                                     └─ Q4: GET <DI Definition>/api/items/:key  (konto usługowe)
```

**Repozytorium i stos (Q-1).** Nowe repo `dbqm45/di-quality` z `di-service-template`: TypeScript uruchamiany przez
Node bez budowania, Fastify, Postgres, zależności w czasie działania tylko `fastify` i `pg`. qa-platform zostaje
poleceniem `qa` (Python) i dostaje tylko klienta wysyłki. Dwa repozytoria, bo usługa ma inny cykl wydań, obraz i
wdrożenie, a reszta usług suity stoi na tym samym stosie (DA4).

**Logowanie w przeglądarce.** Code flow z PKCE do DI Identity jako poufny klient `di-quality` (sekret w
`env/quality.env`), sesja po stronie serwera (w ciasteczku tylko losowy identyfikator, w bazie jego SHA-256), wzorzec
konsoli DI Identity. Role z tokenu: `organization.<alias>.resource_access.di-quality.roles` (`viewer` czyta, `editor`
zakłada projekty i tokeny, `admin` także usuwa). Osoba widzi tylko projekty organizacji, w których ma rolę.

**Model danych** (migracje `NNN_opis.sql`):

| Tabela | Pola | Uwagi |
|---|---|---|
| `projects` | `id`, `organization`, `slug`, `name`, `created_by`, `created_at` | `slug` unikalny w organizacji; odpowiada `project.id` z `qa.yaml` |
| `upload_tokens` | `id`, `project_id`, `hash` (SHA-256), `label`, `expires_at`, `created_by`, `last_used_at`, `revoked_at` | `dqu_…` pokazywany raz; domyślnie 365 dni; najwyżej 10 na projekt |
| `executions` | `id` (identyfikator z `qa`), `project_id`, `status`, `started_at`, `finished_at`, `duration_ms`, `scenario`, `environment`, `commit`, `change`, `items[]`, liczby przypadków, `fingerprint`, `started_by`, `uploaded_at` | klucz (`project_id`, `id`): ponowna wysyłka tego samego przebiegu jest idempotentna |
| `execution_files` | `execution`, `name` (`results.json`, `report.html`, `junit.xml`), `bytes`, `sha256`, `size` | w Postgresie (`bytea`), bez osobnego wolumenu |
| `criterion_results` | `execution`, `story_key`, `criterion` (`AC-n`), `test_case`, `status` | z tagów przebiegu; zasila Q4 |

**Przyjęcie przebiegu.** `POST /api/v1/executions` z `Authorization: Bearer dqu_…`, treść JSON:
`{ results, report_html, junit_xml? }`. Usługa sprawdza token (limiter jak w DI Release: 60 na start, potem 1/s),
rozmiar (najwyżej 20 MB całości, Q-3), `schema_version` i każde pole `results`, które czyta, zanim cokolwiek zapisze;
nieznana wersja schematu to 422 z nazwą wersji. Projekt wynika z tokenu, nigdy z treści. Bez nowych zależności (bez
multipart). Odpowiedź: `201 { url }` — adres przebiegu, który `qa` wpisuje jako `report_url`.

**Raport.** `report.html` jest serwowany taki, jaki przyszedł, pod osobną ścieżką
(`/p/<projekt>/e/<id>/report.html`), z nagłówkami: `Content-Security-Policy: default-src 'none'; style-src
'unsafe-inline'; img-src data:; font-src data:; sandbox`, `X-Content-Type-Options: nosniff`, bez ciasteczek
w odpowiedzi. Raport nie ma skryptów, a `sandbox` odbiera mu też źródło (origin), więc nawet zmieniony plik nie
przeczyta sesji. Strony usługi mają własną CSP (`script-src 'self'; style-src 'self'`). Dowody nie są wysyłane w
pierwszej wersji, więc ich odnośniki w raporcie prowadzą donikąd; strona przebiegu mówi to wprost.

**Retencja (Q-3).** 90 dni od `uploaded_at`; codzienne zadanie usuwa starsze przebiegi, zawsze zostawiając najnowszy
przebieg każdego projektu i środowiska. Wartość w konfiguracji usługi.

**Pokrycie kryteriów (Q4).** Usługa czyta historyjkę z DI Definition (`GET /api/items/:key`, kryteria `AC-n`, od
DI Definition 0.1.91 z każdego źródła) własnym kontem usługowym (`client_credentials`) i łączy je z
`criterion_results` ostatnich przebiegów. Wymaga, żeby DI Definition przyjmował tokeny kont usługowych suity do
odczytu (pkt 10, Q-7).

## 5. Zmiany w innych repozytoriach

| Repo | Zmiana |
|---|---|
| qa-platform | klient wysyłki (`QA_QUALITY_URL`, `QA_QUALITY_TOKEN`), `qa execution upload`, `--upload/--no-upload`, `report_url` z odpowiedzi usługi, wejścia akcji `qa-test`, dokumentacja |
| di-identity | `APP_URL_DI_QUALITY` w przełączniku; w `src/admin/apps.ts` strona ustawień DI Quality (`/settings`); w `docs/plan-admin-console-packages.md` DI Quality przestaje być „signs in on its own” |
| di-deploy | usługa `quality` (i `quality-migrate`, jeśli migracje osobno), `QUALITY_DOMAIN`, rola bazy `QUALITY_DB_PASSWORD` w `postgres/`, `env.example/quality.env`, blok `handle` w Caddyfile, `DI_QUALITY_TAG`, `REDIRECT_DI_QUALITY` i `APP_URL_DI_QUALITY` w `env.example/identity.env`, monitor zdrowia, README „DI Quality” |
| di-contract | `suite.yaml`: wpis usługi `di-quality` (wersja z `package.json`, przypięcie `json-version`); kontrakt bez zmian, dopóki usługa nie wysyła zdarzeń |
| DI Definition | tylko dla Q4: odczyt `GET /api/items/:key` tokenem konta usługowego DI Quality (rola w di-identity) |

## 6. Kroki (każdy osobnym PR, każdy wdrożony)

| Krok | Zakres | Repo | Wdrożenie |
|---|---|---|---|
| Q0 | Ten plan | qa-platform | — |
| Q1 | Repo z szablonu, szkielet: `/health`, logowanie w przeglądarce, strona projektów (pusta) w wyglądzie suity, przełącznik aplikacji, axe-core w CI; obraz i wydanie | di-quality | di-deploy: usługa, domena, baza, Caddy; di-identity: `REDIRECT_`/`APP_URL_DI_QUALITY`; `suite.yaml`; Deploy |
| Q2 | Projekty i tokeny (UI dla `editor`), `POST /api/v1/executions`, retencja; w `qa` wysyłka i `qa execution upload`, akcja `qa-test` | di-quality, qa-platform | Deploy usługi; wydanie `qa` |
| Q3 | Lista przebiegów, strona przebiegu, podgląd raportu z CSP; `report_url` z usługi w `tests.completed` | di-quality, qa-platform | Deploy usługi; wydanie `qa` |
| Q4 | Pokrycie kryteriów historyjki | di-quality (+ DI Definition, di-identity) | Deploy obu |
| P | Pilotaż: jeden produkt suity (Sprintdeck z planu `qa scenario draft`) wysyła przebiegi z CI | repo produktu | — |

Q1 sam niczego nie przyjmuje, ale daje działający kafelek i logowanie na serwerze, więc problemy z domeną, bazą i
klientem OIDC wychodzą przed pracą nad danymi.

## 7. Bezpieczeństwo

- Token projektu tylko do wysyłki; nigdy nie czyta. Przechowywany jako SHA-256, porównywany w stałym czasie,
  pokazywany raz, z datą wygaśnięcia; użycie i odwołanie w dzienniku zdarzeń projektu.
- Treść z CI jest niezaufana: nazwy przypadków, komunikaty błędów i tagi idą do HTML usługi tylko przez escapowanie;
  `report.html` tylko w piaskownicy (pkt 4).
- Sekrety są maskowane przez `qa` przed zapisem `results.json` i raportu; usługa niczego nie odmaskowuje i nie loguje
  treści przebiegów.
- Żądania usługi wychodzą tylko do DI Identity i DI Definition z adresów w konfiguracji, nigdy z treści żądania.
- Dostęp do projektu wyłącznie przez organizację z tokenu; izolacja sprawdzana testem z dwiema organizacjami.

## 8. Testy

- di-quality: trasy z tokenem i bez, role (`viewer` nie zakłada tokenu), dwie organizacje, idempotentna ponowna
  wysyłka, limity rozmiaru i limiter, zła `schema_version`, retencja zostawiająca najnowszy przebieg, nagłówki raportu;
  testy bazy na Postgresie w CI; strony przez axe-core (WCAG 2.0/2.1 A i AA) z prawdziwą CSP.
- qa-platform: klient wysyłki z fałszywym serwerem (201, 401, 413, 422, sieć), token nigdy w komunikacie, wysyłka nie
  zmienia kodu wyjścia `qa test`, `report_url` z odpowiedzi.
- di-deploy: `docker compose config` z szablonami, test, że sekret DI Quality jest tylko w `env/quality.env`.

## 9. Poza zakresem

Uruchamianie scenariuszy przez usługę (centralny runner), dowody (zrzuty, wideo, ślady), logowanie CI tokenem OIDC
GitHuba zamiast tokenu projektu, edycja scenariuszy w przeglądarce, blokowanie bramki wynikiem testów (decyzja w pdi
po zebraniu danych, DV8), metryki wiarygodności testów (DV8).

## 10. Decyzje

Przyjęte przez właściciela 2026-12-14:

| # | Pytanie | Decyzja |
|---|---|---|
| Q-1 | Gdzie mieszka usługa? | Nowe repo `dbqm45/di-quality` z `di-service-template` (TypeScript, Fastify, Postgres); qa-platform zostaje poleceniem `qa`. |
| Q-2 | Jak CI wysyła przebieg? | Token projektu (`dqu_…`), jak tokeny wysyłki w DI Release; OIDC GitHuba później. |
| Q-3 | Co usługa przechowuje? | `results.json`, `report.html` i JUnit, najwyżej 20 MB na przebieg, 90 dni; dowody później. |

Do decyzji:

| # | Pytanie | Rekomendacja |
|---|---|---|
| Q-4 | Widoczność repo `di-quality`. Sesja może utworzyć tylko repo prywatne; qa-platform, pdi i ci_for_sdlc są publiczne. | Utworzyć prywatne z szablonu; właściciel zmienia na publiczne w ustawieniach, jeśli chce jak qa-platform. |
| Q-5 | Domena | `QUALITY_DOMAIN`, np. `quality.<domena suity>`, jak `definition.` i `control.`. |
| Q-6 | Czy `qa test` wysyła do usługi sam, gdy są `QA_QUALITY_URL` i `QA_QUALITY_TOKEN`? | Tak, jak wysyłka do pdi: opt-in zmiennymi, `--no-upload` dla jednego przebiegu; błąd wysyłki to notatka na stderr, nie zmienia kodu wyjścia. |
| Q-7 | Q4: jak usługa czyta DI Definition? (a) konto usługowe DI Quality z rolą odczytu w DI Definition (zmiana w ci_for_sdlc i di-identity); (b) wspólny `CI_READ_TOKEN` w konfiguracji usługi | (a): bez współdzielonego sekretu, jak DI Definition czyta pdi (`di-decision:decisions-reader`); do decyzji przed Q4, nie blokuje Q1–Q3. |
