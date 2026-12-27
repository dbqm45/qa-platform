# Plan: `qa scenario draft` — scenariusze testów z kryteriów akceptacji

Stan: 2026-12-14, decyzje D-1…D-5 przyjęte przez właściciela tego samego dnia (pkt 11). Repozytorium:
dbqm45/qa-platform (DI Quality).

## 1. Problem

DI Quality umie uruchamiać scenariusze Gherkin, zbierać dowody i wysyłać wynik do DI Decision (`tests.completed`), ale
żaden produkt suity nie ma jeszcze ani jednego scenariusza. Pisanie ich od zera jest tym krokiem, na którym wszystko
staje. Tymczasem DI Definition zna już kryteria akceptacji gotowych historyjek (`AC-1…AC-n`, z rozbiciem na Given /
When / Then), a jego karta „Acceptance criteria ↔ tests” czeka na wyniki testów nazwane `KLUCZ/AC-n`.

Cel: z gotowej historyjki do uruchamialnych scenariuszy z jawnym śladem do kryteriów, z człowiekiem, który zatwierdza
każdy krok, i bez dopisywania wymagań, których nie ma w historyjce.

Wzorzec: przepływ „lista testów → akceptacja → kroki → akceptacja → zapis” i zasady projektowania testów z narzędzia
zespołu EVAPL (przegląd 2026-12-14). Bierzemy pomysły, nie pliki: tamto narzędzie pisze do Xray, my piszemy Gherkin.

## 2. Co już jest (fakty)

| Element | Gdzie | Co daje |
|---|---|---|
| Kryteria z identyfikatorami | DI Definition, `GET /api/items/:key` → `source.acScenarios[]` (`id` = `AC-n`, `format`, `given[]`, `when`, `then[]`, `text`) oraz `item.readiness` | wejście: co testować i czy historyjka jest gotowa |
| Odczyt API DI Definition | `CI_READ_TOKEN` albo token maszyny w trybie kont (`Authorization: Bearer`); na produkcji odczyt bez tokenu to 401 | dostęp z `qa`: decyzja D-2 |
| Ślad kryterium do testu | DI Definition czyta JUnit XML; nazwa albo klasa testu z `KLUCZ/AC-n` łączy test z kryterium; reguły TEST-001…003 | wyjście: karta „AC ↔ tests” |
| Wynik dla bramki | `qa test --change CHG-n --item KEY` → `tests.completed` do pdi | wyjście: dowód przy bramce w DI Decision |
| Słownik kroków | `docs/steps.md`: nawigacja, interakcje, asercje UI, żądania i asercje API; lokatory `testid:`, `role:`, `label:`, `text:`, `css:` | scenariusz musi używać tych kroków, inaczej się nie skompiluje |
| Tagi scenariuszy | dozwolone znaki: litery, cyfry, `.`, `:`, `-`, `_` (bez `/`); trafiają do `metadata.tags` | nośnik śladu w pliku `.feature` |
| Kompilacja | `qa scenario compile` nazywa kroki bez implementacji | scenariusz-szkic jest widoczny jako niegotowy, nie jako zielony |

## 3. Przepływ

```
qa scenario draft PAY-124
  1. pobierz historyjkę z DI Definition (albo z pliku, D-2); odmów, jeśli NOT READY (pokaż powody, D-1)
  2. lista testów: na każde AC co najmniej jeden pozytywny; negatywne i brzegowe tylko z treści AC
  3. bramka 1 (człowiek): tabela AC × test × typ × „automatyzować?” — OK / popraw / usuń
  4. kroki tylko dla zatwierdzonych: Given/When/Then w słowniku qa; czego nie da się wyrazić, zostaje
     jako krok-szkic z TODO
  5. sprawdzenia mechaniczne: każde AC ma test, brak duplikatów, nic spoza historyjki, plik się waliduje
  6. bramka 2 (człowiek): tylko scenariusze oznaczone do uwagi
  7. zapis: qa/scenarios/<KLUCZ>.feature w repo produktu (D-4): nowy plik albo różnica do istniejącego,
     nigdy cicha nadpisówka
```

Ponowne uruchomienie dla tej samej historyjki to synchronizacja (pkt 6): pokazuje tylko różnicę.

## 4. Wyjście

```gherkin
@PAY-124
Feature: PAY-124 Retry payment

  # AC-2: Given a failed card payment, when the user taps Retry, then the payment is sent again
  @PAY-124:AC-2 @pos
  Scenario: PAY-124/AC-2 Retry sends the payment again
    Given the user opens "/checkout/failed"
    When the user clicks "role:button=Retry"
    Then the page shows "Payment sent"
```

- Ślad w tagu `@KLUCZ:AC-n` (tag nie może mieć `/`) i w nazwie scenariusza `KLUCZ/AC-n …`, której szuka DI Definition.
- Nowa opcja `qa test --junit PLIK`: JUnit XML z nazwą przypadku = nazwa scenariusza, więc karta „AC ↔ tests” działa
  bez zmian w DI Definition.
- `--item` do `tests.completed` uzupełnia się sam z tagów `@KLUCZ` (jawne `--item` dalej wygrywa).
- Treść kryterium w komentarzu nad scenariuszem: przegląd w PR widzi, co test sprawdza i skąd się wziął.

## 5. Deterministycznie albo z LLM

Zasada qa-platform: rdzeń działa bez LLM. Proponuję dwa poziomy:

- **Bez LLM (zawsze):** AC w formie Given/When/Then staje się jednym pozytywnym scenariuszem-szkicem. Zdania kryterium
  trafiają jako kroki; te, które pasują do słownika qa, są gotowe, reszta jest oznaczona `# TODO: krok spoza słownika`.
  Kompilacja pokazuje je jako niegotowe. Kryterium w wolnej formie daje pusty scenariusz z treścią AC w komentarzu.
- **Z LLM (opcjonalnie, `--assist`):** propozycje przypadków negatywnych i brzegowych oraz kroków w słowniku qa. Model
  dostaje tylko tekst historyjki, listę kroków i, jeśli podano, mapę ekranu (`--pages FILE`: adresy, lokatory). Każda
  propozycja musi cytować zdanie z historyjki; propozycja bez cytatu, którego nie ma w źródle, jest odrzucana. Wynik
  ma kształt JSON sprawdzany schematem; zły JSON to błąd, nie zgadywanie.

## 6. Synchronizacja po zmianie historyjki

Dla istniejącego `qa/scenarios/<KLUCZ>.feature`: każdy scenariusz z tagiem `@KLUCZ:AC-n` dostaje stan
`ZOSTAW` (kryterium bez zmian), `DO PRZEGLĄDU` (treść kryterium się zmieniła: inny komentarz niż AC), `DODAJ` (nowe
kryterium bez scenariusza) albo `USUŃ` (kryterium zniknęło, jak reguła TEST-003). Zmiany tylko po akceptacji
pozycji; scenariusz do usunięcia najpierw dostaje tag `@obsolete` i komentarz z datą, a znika w następnym kroku.

## 7. Zasady projektowania (do `docs/test-design.md`)

- Wyrocznią jest wymaganie, nigdy obecne zachowanie aplikacji ani kod.
- Jeden scenariusz sprawdza jedno kryterium albo jedno zachowanie; zwykle 2–7 kroków.
- Każde AC ma co najmniej jeden scenariusz `@pos`; `@neg` i `@edge` tylko tam, gdzie AC je uzasadnia; limit
  scenariuszy na jedno AC w `qa.yaml` (domyślnie 4).
- Dokładne etykiety i komunikaty z historyjki albo projektu; adresy i kody HTTP z kontraktu OpenAPI.
- Asynchroniczność: czekanie na stan, nie na czas.
- „Automatyzować?”: tak dla powtarzalnych, tanich, z wynikiem w tekście, stanie, adresie albo kodzie HTTP; nie dla
  wyglądu i oceny człowieka; „później”, gdy blokuje niedostępny system albo niejasne wymaganie.

## 8. Kroki (każdy osobnym PR)

| Krok | Zakres | Typ |
|---|---|---|
| D1 | `qa test --junit PLIK` i tagi `@KLUCZ` / `@KLUCZ:AC-n` → `items` w `tests.completed` | `feat(cli)` |
| D2 | Źródło historyjki: klient API DI Definition (`QA_DEFINITION_TOKEN`, D-2) i plik JSON w kształcie `source` (offline, testy) | `feat(cli)` |
| D3 | `qa scenario draft <KLUCZ>` bez LLM: lista, bramka 1, szkic, sprawdzenia, zapis; `docs/test-design.md` | `feat(cli)` |
| D4 | Synchronizacja (pkt 6) | `feat(cli)` |
| D5 | `--assist` z LLM przez API Anthropic (pkt 5, D-3), za opcją, z zestawem wzorcowym przed włączeniem domyślnie | `feat(cli)` |
| P | Pilotaż w Sprintdecku: 3–5 historyjek, scenariusze z D3 w `qa/`, akcja `qa-test@vX.Y.Z` w CI, wynik do pdi | osobne repo |

D1 przydaje się od razu, nawet bez reszty: scenariusze pisane ręcznie też zaczną zasilać kartę „AC ↔ tests”.

Stan: D1–D5 zrobione (D5 za opcją). W D3 bramki czytają odpowiedzi ze standardowego wejścia (testy podają je jak plik), a `--yes`
przyjmuje wszystko w skryptach, więc osobny plik `--answers` okazał się zbędny. Opis polecenia: `docs/scenarios.md`,
„Drafting scenarios from a story”. W D4 do czterech stanów z pkt 6 doszły dwa: `PRZENUMERUJ` (ta sama treść ma teraz
inny numer, decyzje porównują treść, nie numer) i `USUŃ` jako drugi krok po `@obsolete`; notatki „Not automated”
z nagłówka idą za swoimi kryteriami tak samo. D5 jest za opcją `--assist` (dodatek `qa-platform[assist]`, oficjalny
SDK Anthropic, model `claude-opus-5-5` z wysokim wysiłkiem, `QA_ASSIST_MODEL` na inny, odmowa ponawiana na domyślnym
modelu zapasowym API). Do modelu idą tylko wybrane w bramce 1 kryteria, słownik kroków i mapa stron (`--pages`);
odpowiedź to JSON o stałym kształcie. Przypadek bez dosłownego cytatu z kryterium, bez kroku `Then`, z nieznanym
kryterium lub ponad limit 3 na AC jest odrzucany z powodem, a każdy zostały człowiek zatwierdza osobno.

Zestaw wzorcowy jest w `evals/assist/` (opis: jego `README.md`): 24 historyjki (po 8 z przykładowego sklepu,
Sprintdecka i zestawu `story-shape` kontraktu suity, po polsku i angielsku, w GWT, EARS i wolnej formie), w tym 6
kontrolnych bez powodu do przypadku negatywnego, oraz 45 oczekiwanych przypadków spisanych ręcznie z samych kryteriów
(`gold.json`, do czytania `gold.md`). `tools/assist_eval.py` puszcza je tak jak `--assist --yes` i ocenia bez sędziego
LLM: propozycja trafia, gdy ma kryterium i rodzaj oczekiwanego przypadku, a ich cytaty się pokrywają; reszta czeka na
ocenę człowieka (`reviewed`: trafna albo zmyślona). Progi włączenia domyślnie: co najmniej 70% oczekiwanych
znalezionych, co najwyżej 10% zmyślonych, 5 z 6 kontrolnych czystych, co najwyżej 20% odrzuconych, żadnej odmowy.
Wyrocznia (`--fake gold`) przechodzi, pusta odpowiedź (`--fake empty`) nie; obie są w testach.

Płatny przebieg odbył się 2026-12-26 na `claude-opus-5-5` (pilot 3 historyjek, potem 24 × 2, razem 1,80 USD, średnio
11,5 s na odpowiedź). Pełny: 79 z 90 oczekiwanych znalezionych (88%), żadnej odmowy, ucięcia ani odrzucenia, 54%
kroków ze słownika. 44 propozycje spoza oczekiwanych mają ocenę (38 wpisów `reviewed`): 5 zmyślonych (najwyżej 10
z 142 zachowanych, poniżej 10%), reszta trafna. Nie przeszedł próg kontrolnych: czyste 7 z 12 przebiegów (58%, próg
83%); SHAPE-7 i SHAPE-8 dały propozycje w obu przebiegach, SHAPE-6 w jednym. Dlatego `--assist` zostaje na żądanie
i nie jest włączane domyślnie. Polecenie dla modelu mówi teraz wprost, że pusta lista jest dobrą odpowiedzią, i
wymienia to, co model proponował w kontrolnych, jako nie-przypadki: krok „But”/„not”, który kryterium już ma,
pozytywny przypadek z innymi danymi i działanie, o którym kryterium nie mówi (powtórzenie, powrót, wylogowanie).
Z tym poleceniem (2026-12-26): kontrolne czyste 12 z 12 (osobno i w pełnym przebiegu), pełny przebieg 66 z 90
znalezionych (73%), 0 z 70 zmyślonych, 0 odrzuconych, 1,19 USD. Wszystkie progi przechodzą, ale „znalezione” spadło
z 88% i jest tylko 3 punkty nad progiem, w granicach rozrzutu między przebiegami (10–14 punktów). Dlatego włączenie
domyślnie czeka na drugi pełny przebieg z co najmniej 70%; zmiana domyślna będzie osobnym PR. Drugi przebieg dał
63 z 90 (70%, równo na progu), 0 z 66 zmyślonych, kontrolne 12 z 12. Straty (SHOP-2 0 z 4, DECK-3 2 z 6) to przypadki
z liczby prób i osób, które kryterium samo wymienia, a które zakaz „powtarzania działania” i „innego użytkownika”
odcinał. Reguła zakazuje teraz tylko działań, osób i sytuacji, których kryterium nie wymienia; policzone próby i
wymienione osoby mogą dać przypadek; przykłady w poleceniu nie pochodzą z zestawu. Pełny przebieg z tym brzmieniem
(2026-12-26): 70 z 90 znalezionych (78%), 0 z 77 zmyślonych, kontrolne 12 z 12, 0 odrzuconych, 1,23 USD. Wszystkie
progi przechodzą z zapasem 8 punktów. Włączenie domyślnie to osobna decyzja: z `--assist` kryteria historyjki idą do
modelu poza `qa`, więc domyślne włączenie musi mówić, kiedy wolno je wysłać bez pytania.
Decyzja (przyjęta 2026-12-27): [`plan-assist-default.pl.md`](plan-assist-default.pl.md).
Ograniczenie oceny: werdykt jest przypisany do kryterium, rodzaju i cytatu, więc dwie propozycje z tym samym cytatem
dostają ten sam werdykt (DECK-4 AC-2: zmyślona z pilota i trafna z pełnego przebiegu; zostaje trafna).

## 9. Testy

- D1: JUnit zgodny z parserem DI Definition (ta sama próbka co jego `fixtures/junit`), tagi → `items`, znaki
  specjalne w nazwach.
- D2: klient z fałszywym serwerem (200, 401 bez tokenu w komunikacie, 404, zły kształt), plik offline.
- D3: AC w GWT, EARS i wolnej formie (próbki z zestawu `story-shape` kontraktu suity), kroki ze słownika i spoza
  niego, bramki jako wejście z pliku odpowiedzi (`--answers`), żeby dało się je testować bez terminala.
- D4: każda z czterech decyzji, w tym przenumerowane kryteria.
- D5: odrzucenie propozycji bez cytatu, zły JSON, limit na AC; zestaw wzorcowy 24 historyjek (`evals/assist/`)
  przed domyślnym włączeniem, w testach z wyrocznią i pustą odpowiedzią.

## 10. Poza zakresem

Xray, Jira i Figma bezpośrednio (źródłem jest DI Definition); generowanie kodu testów w innych językach; uruchamianie
scenariuszy na produkcji (środowiska chronione już to blokują).

## 11. Decyzje (przyjęte 2026-12-14)

Właściciel przyjął wszystkie rekomendacje. Zmiana którejś z nich to zmiana tego planu w osobnym PR.

| # | Pytanie | Decyzja |
|---|---|---|
| D-1 | Czy `draft` ma odmawiać dla historyjki NOT READY? | Tak, z listą powodów; `--force` zostawia ślad w komentarzu pliku. |
| D-2 | Jak `qa` czyta DI Definition na produkcji? (a) token odczytu `CI_READ_TOKEN` w zmiennej `QA_DEFINITION_TOKEN`; (b) `qa login` i token suity przyjmowany przez DI Definition (zmiana w ci_for_sdlc i di-identity); (c) tylko plik eksportu | Na start (a) i (c); (b) później, gdy DI Definition zacznie przyjmować tokeny innych aplikacji suity. |
| D-3 | LLM w D5: przez Claude Code (`claude -p`, jak w narzędziu EVAPL), przez API Anthropic, czy wcale? | API Anthropic za opcją, z kluczem w zmiennej środowiskowej; D1–D4 działają bez LLM. |
| D-4 | Gdzie leżą scenariusze produktu? | W repo produktu (`qa/` z `qa.yaml`), obok kodu, przeglądane w PR. |
| D-5 | Język scenariuszy | Angielski, jak kod i słownik kroków qa; treść AC w komentarzu w oryginale. |
