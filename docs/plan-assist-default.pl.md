# Plan: `--assist` domyślnie przy bramce modeli organizacji

Stan: przyjęty 2026-12-27 (decyzje w §6); kroki 1 i 2 zrobione (qa 0.3.3), krok 3 czeka.
Poprzedza go ocena na zestawie wzorcowym ([`plan-scenario-draft.pl.md`](plan-scenario-draft.pl.md), §8): z qa 0.3.2
znalezione 78%, zmyślone 0, kontrolne czyste 12 z 12. Progi jakości przechodzą, więc zostaje pytanie, kiedy
`qa scenario draft` może wysłać kryteria historyjki do modelu bez `--assist`.

## 1. Cel

Osoba, której organizacja wskazała w DI Identity własną bramkę modeli, dostaje przy szkicu propozycje przypadków
negatywnych i brzegowych bez dopisywania `--assist`. Bez bramki wszystko działa jak dziś: propozycje tylko na żądanie.

## 2. Fakty (z kodu, 2026-12-27)

- `_assist_gateway()` (`apps/cli/qa_cli/main.py`) pyta DI Quality o bramkę (`GET /api/v1/model`,
  `qa_execution/model_gateway.py`): bez `QA_QUALITY_URL` nie ma organizacji i `--assist` pyta Anthropic wprost;
  `404` znaczy „organizacja nie ma bramki” i też Anthropic; każda inna odpowiedź zatrzymuje `--assist`.
- Bez `QA_QUALITY_TOKEN` `qa` bierze osobę z `qa login` (`_sign_in()`); brak sesji to dziś błąd `--assist`.
- Bramka w protokole `anthropic` idzie przez SDK z dodatku `qa-platform[assist]`; w protokole `openai` przez `httpx`,
  bez dodatku.
- `--yes` zachowuje każdą propozycję bez pytania; zasadą szkicu jest, że człowiek ocenia każdy przypadek.
- Przy istniejącym pliku (synchronizacja) `--assist` odmawia; działa z `--overwrite`.
- Połączenie z bramką (`model-connection.schema.json` w dbqm45/di-contract) nie ma przełącznika per aplikacja:
  pola to adres, uwierzytelnienie, protokół, modele, sprawdzenia i autor zmiany. DI Definition i DI Channels
  używają bramki organizacji bez pytania osoby.
- Zestaw wzorcowy mierzył `claude-opus-5-5` przez API Anthropic; bramka może podawać inny model.
- Akcja GitHub (`action.yml`) nie rysuje szkiców, więc CI tej zmiany nie dotyczy.

## 3. Decyzje

- **A1. Domyślnie tylko przy bramce.** Propozycje bez `--assist` tylko wtedy, gdy DI Quality odpowiada `200`
  (organizacja ma bramkę). Administrator organizacji już zdecydował, dokąd idą dane jej historyjek, tak samo jak dla
  DI Definition i DI Channels.
- **A2. Bez bramki bez zmian.** Brak `QA_QUALITY_URL` albo `404`: propozycje tylko z `--assist`, a wtedy do Anthropic
  wprost, z tym samym zdaniem co dziś („the criteria are sent to Anthropic”).
- **A3. Nigdy domyślnie z `--yes`.** W trybie bez pytań propozycje nie przeszłyby przez człowieka. `--yes --assist`
  działa jak dziś, bo to jawny wybór.
- **A4. Wyłączenie.** `--no-assist` na jeden szkic; w `qa.yaml` `project.assist: auto | off` (domyślnie `auto`) dla
  projektu, który nie chce propozycji. Przełącznik całej organizacji w DI Identity to zmiana kontraktu
  `model-connection` (pole z listą aplikacji): poza tym planem, zrobimy ją, gdy organizacja o nią poprosi.
- **A5. Błąd nie zatrzymuje szkicu.** W trybie domyślnym nieczytelne DI Quality, brak sesji `qa login`, brak dodatku
  przy protokole `anthropic`, błąd bramki, odmowa albo ucięta odpowiedź dają jedną linię `--assist skipped: <powód>`
  i szkic samych pozytywnych scenariuszy. Tryb domyślny nigdy nie pyta Anthropic wprost. Z jawnym `--assist`
  błąd zatrzymuje szkic jak dziś.
- **A6. Synchronizacja bez propozycji.** Przy istniejącym pliku tryb domyślny nic nie dodaje (jawne `--assist` nadal
  odmawia); z `--overwrite` działa jak przy nowym pliku.
- **A7. Widać, skąd propozycje.** Linia przed pytaniem do modelu: `Asking <model> through <organization>'s model
  gateway for negative and edge cases (on with your organization's gateway; --no-assist skips it)...`; propozycje
  w pliku mają, jak dziś, komentarz `Proposed by --assist from: "…"`.

## 4. Kroki (każdy osobnym PR)

1. **qa: tryb domyślny** (`feat`; w 0.x łatka: qa 0.3.3, dbqm45/qa-platform#29). Zrobione.
   - Czysta funkcja `assist_choice(flag, config, yes, existing)` → `explicit` / `auto` / `off`, z tabelą przypadków
     w testach jednostkowych.
   - `--assist/--no-assist` (domyślnie brak wyboru), `project.assist` w `qa_schemas/project.py`.
   - `_assist_cases()` w trybie `auto`: bramka albo nic; błędy według A5.
   - Testy CLI z fałszywym DI Quality: `200`, `404`, `500`, brak `QA_QUALITY_URL`, brak sesji, `--yes`, istniejący
     plik, `--no-assist`, `assist: off`. Test „bez bramki wszystko jak dziś”: bez `--assist` nie ma żadnego żądania
     do modelu ani do DI Quality.
   - Dokumentacja: `docs/scenarios.md`, `docs/configuration.md`, ten plan.
   - YAML 1.1 czyta gołe `off` jako `false`, więc `project.assist` przyjmuje `false` jako `off`; `on` jest
     odrzucane (czytałoby się jak „zawsze”).
2. **suite.yaml**: qa 0.3.3 w dbqm45/di-contract (#208). qa to CLI, więc bez di-deploy. Zrobione.
3. **Opcjonalnie: ocena modelu organizacji.** `tools/assist_eval.py run --gateway` przez tę samą ścieżkę co `qa`,
   żeby organizacja z innym modelem zmierzyła go na zestawie wzorcowym przed pilotem.

## 5. Poza zakresem

- Przełącznik per aplikacja w DI Identity (zmiana kontraktu, A4).
- Domyślne propozycje bez bramki organizacji.
- Propozycje w CI i w akcji GitHub.

## 6. Decyzje (przyjęte 2026-12-27)

1. A3: `--yes` wyłącza tryb domyślny.
2. A4: wystarczą `--no-assist` i `project.assist` w `qa.yaml`, bez przełącznika organizacji.
3. Krok 3 czeka, aż pierwsza organizacja poda bramkę z innym modelem niż Claude.
