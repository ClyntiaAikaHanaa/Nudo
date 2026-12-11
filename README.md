<p align="center">
  <img src="docs/assets/nudo-icon.png" width="128" alt="Nudo app icon">
</p>

<h1 align="center">Nudo</h1>

<p align="center">
  <strong>Get things done, smarter.</strong><br>
  A PyQt6 desktop planner that turns a weekly schedule, a task list and a travel estimate into one
  morning plan, with an AI assistant that can run entirely on your own machine.
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat&logo=python&logoColor=white" alt="Python 3.11 or newer">
  <img src="https://img.shields.io/badge/PyQt6-6.7-413CE1?style=flat&logo=qt&logoColor=white" alt="PyQt6">
  <img src="https://img.shields.io/badge/Platform-Windows%20x64-0078D4?style=flat&logo=windows&logoColor=white" alt="Windows x64">
  <img src="https://img.shields.io/badge/Store-SQLite-003B57?style=flat&logo=sqlite&logoColor=white" alt="SQLite storage">
  <img src="https://img.shields.io/badge/AI-Ollama%20%7C%20Gemini-6E56CF?style=flat" alt="Ollama or Gemini">
  <img src="https://img.shields.io/badge/License-GPL--3.0-2f6f3f?style=flat" alt="GPL 3.0 license">
</p>

<p align="center">
  <img src="docs/screenshots/tasks-dark.png" width="920" alt="The Tugas page of Nudo in the Nudo Ungu dark palette">
</p>

Nudo (the repository is still named SmartPlaner) is a single window with six pages. It is built for a
student who has a lecture timetable, a pile of deadlines, and a commute that has to be planned before
the alarm goes off. The interface is in Indonesian, while the code, its comments and this README are in
English. Everything is local first: the data lives in a SQLite file, the settings live in a `.env` file
next to the code, and the assistant keeps working with no API key at all.

---

## Table of contents

- [Highlights](#highlights)
- [Gallery](#gallery)
- [How the code flows](#how-the-code-flows)
- [Project layout](#project-layout)
- [Getting started](#getting-started)
- [Configuration](#configuration)
- [Privacy](#privacy)
- [Tests](#tests)
- [Tech stack](#tech-stack)
- [License](#license)

---

## Highlights

### The morning plan

The **Hari ini** page answers one question before anything else: when do I get up and when do I leave.
One card shows the wake time, the departure time and the first event, then breaks the gap into
preparation, travel, buffer and early arrival with the clock time under each block. Switching the travel
mode between motorbike, car, on foot or public transit re-estimates the whole chain. The same page keeps
today's schedule, adaptive activity suggestions and an interactive to do list in one row of cards.

### The week at a glance

**Jadwal mingguan** carries a summary table (first event, start, wake, leave, travel, status for every
day), a calendar view for the same week, and headline numbers: the earliest wake-up, the total lecture
hours, and the busiest day. Each row opens a detail drawer with the travel estimate for that day.

### Tasks, with real rules

**Tugas** groups work by urgency (today, tomorrow, this week), with search, filters by state and source,
and sorting by deadline. Deadlines render as readable WIB timestamps plus a relative label such as
`2 hari lagi`.

A read-only Moodle iCalendar feed can be synced on a timer. Imported rows get a `DARI OLU` badge, are
upserted by iCalendar UID, and receive an automatic priority from how close the deadline is. Events that
disappear from the feed are flagged rather than deleted, and a manual priority never gets overwritten by
the next sync.

### An assistant that respects the network

The **Chat AI** panel slides in from the right over any page and leaves the page behind it usable. It is
served by a local Ollama model, by Google Gemini, or by neither: without a key it replies from your own
data in demo mode and says so in the header.

The local server is started lazily for the first request and stopped again after an idle timeout you
choose in Settings, so the app never leaves a model process running behind your back. Every request is
wrapped in a compact context built from tasks, today's plan and the week, and the panel keeps its history
in SQLite across restarts.

The same providers power **Saran aktivitas**: the card proposes things to do with the free time you
actually have, and the `Saran lain` button asks for a different set while avoiding the titles already on
screen. Each suggestion can be pushed straight into the to do list.

### Notes, PDFs, and the look of it

- **Catatan Kilat** is a scratchpad with a small markdown editor (bold, italic, underline, heading,
  lists), a rail of saved notes with relative timestamps, swipe to delete with an undo toast, and a
  pop-in animation when a note lands.
- **Alat PDF** takes a drag and drop queue and either merges it into one file or converts each entry,
  with a target size slider that runs from maximum compression to original quality and a live progress
  chip while the worker runs.
- **Pengaturan** exposes seven palettes in dark and light, a follow-Windows mode, three GPU background
  effects (Horizon, Pinch, Rise) with a live preview, plus travel, sync and API settings.
- Locations come from a pin-on-map picker (Leaflet inside a WebEngine view) with HERE geocoding, routing,
  cached estimates and quota tracking. When no HERE key is configured the planner falls back to clearly
  labelled estimates instead of failing.

---

## Gallery

<table>
  <tr>
    <td width="50%">
      <img src="docs/screenshots/today-dark.png" width="100%" alt="The Hari ini page with the morning plan card">
    </td>
    <td width="50%">
      <img src="docs/screenshots/weekly-dark.png" width="100%" alt="The Jadwal mingguan summary table">
    </td>
  </tr>
  <tr>
    <td><b>Hari ini.</b> The plan card sits on the GPU background, with today's schedule, suggestions and the to do list below it.</td>
    <td><b>Jadwal mingguan.</b> Every day of the week with its wake-up, departure and travel estimate.</td>
  </tr>
  <tr>
    <td>
      <img src="docs/screenshots/scratchpad-dark.png" width="100%" alt="The Catatan Kilat scratchpad">
    </td>
    <td>
      <img src="docs/screenshots/pdf-tools-dark.png" width="100%" alt="The Alat PDF queue">
    </td>
  </tr>
  <tr>
    <td><b>Catatan Kilat.</b> A scratchpad editor with the saved notes rail on the right.</td>
    <td><b>Alat PDF.</b> A drop queue with merge, convert and target size controls.</td>
  </tr>
  <tr>
    <td>
      <img src="docs/screenshots/settings-appearance-dark.png" width="100%" alt="The palette picker in Pengaturan">
    </td>
    <td>
      <img src="docs/screenshots/chat-light.png" width="100%" alt="The floating Chat AI panel in light mode">
    </td>
  </tr>
  <tr>
    <td><b>Pengaturan.</b> Seven palettes, dark or light, and the background effect picker.</td>
    <td><b>Chat AI.</b> The floating panel over a light page, answering from local data in demo mode.</td>
  </tr>
</table>

<p align="center">
  <img src="docs/screenshots/today-light.png" width="920" alt="The morning plan card in the light variant of the Nudo Ungu palette">
</p>

<p align="center">
  <i>The same palette in its light variant. Every one of the seven ships in both modes.</i>
</p>

---

## How the code flows

One process, one window, and a strict line between the widgets and everything that can be tested without
them. The UI never touches SQLite or the network directly: it calls a service, the service calls a
repository or a provider, and long work runs in a `QThread` that reports back through a queued signal.

The flow is drawn the way a flowchart is meant to be drawn: one start, one end, a diamond for every
branch, and a label on every edge that leaves a diamond. The program is too big for a single readable
page, so it is split the standard way, into a main flow and the subroutines it calls.

| Symbol | Shape | Meaning here |
| --- | --- | --- |
| Terminator | `([text])` | The program starts or exits |
| Input output | `[/text/]` | Data crosses to or from the user, a file or the screen |
| Process | `[text]` | One operation the code performs |
| Decision | `{text}` | A branch, and each outgoing edge carries its condition |
| Predefined process | `[[text]]` | A function, a service call or a worker thread |
| Database | `[(text)]` | A read or a write against SQLite |
| On page connector | `((A))` | The flow jumps back to the render loop |

### The main flow

```mermaid
%%{init: {"flowchart": {"nodeSpacing": 46, "rankSpacing": 44, "wrappingWidth": 170}} }%%
flowchart TD
    START(["Start"]) --> ENV[/Read the env keys/]
    ENV --> GL["Set OpenGL and the app font"]
    GL --> BUILD[["build_application"]]
    BUILD --> DB[("Open SQLite, create tables")]
    DB --> FEED{"Feed URL set"}
    FEED -- "Yes" --> SYNC["Start the sync timer"]
    FEED -- "No" --> NOSYNC["Local data only"]
    SYNC --> SHELL
    NOSYNC --> SHELL["Build MainWindow"]
    SHELL --> SHOW[/"Show the window"/]
    SHOW --> LOOP((A))
    LOOP --> EXIT{"Close asked"}
    EXIT -- "Yes" --> CLN["Stop timers and workers"]
    CLN --> STOP(["Exit"])
    EXIT -- "No" --> PICK{"Page chosen"}

    PICK -- "Hari ini" --> P1[["Today plan flow"]]
    PICK -- "Jadwal" --> P2[["Week flow"]]
    PICK -- "Tugas" --> P3[["Task flow"]]
    PICK -- "Catatan" --> P4[["Scratchpad flow"]]
    PICK -- "PDF" --> P5[["PDF tools flow"]]
    PICK -- "Setting" --> P6[["Settings flow"]]

    P1 --> LOOP
    P2 --> LOOP
    P3 --> LOOP
    P4 --> LOOP
    P5 --> LOOP
    P6 --> LOOP
```

### Inside each page

The six boxes above are subroutines, so each one is drawn on its own below. Every branch ends at the
connector `A`, which hands control back to the render loop in the main flow.

### Inside the planning pages

```mermaid
%%{init: {"flowchart": {"nodeSpacing": 24, "rankSpacing": 38, "wrappingWidth": 150}} }%%
flowchart TD
    H(("Hari ini")) --> T1
    W(("Jadwal")) --> W1
    K(("Tugas")) --> K1

    T1[/"Load today's rows"/] --> T2{"Route cached"}
    T2 -- "Yes" --> T4["Read the cached minutes"]
    T2 -- "No" --> T3[["Ask HERE, cache it"]]
    T3 --> T4
    T4 --> T5[/"Show wake, leave, arrive"/]
    T5 --> T6{"AI provider set"}
    T6 -- "Yes" --> T7[["Ask the model, validate"]]
    T6 -- "No" --> T8["Build the demo plan"]
    T7 --> T9[/"Show the suggestions"/]
    T8 --> T9
    T9 --> LOOP((A))

    W1[/"Open the week"/] --> W2{"Summary or grid"}
    W2 -- "Summary" --> W3["One row per day"]
    W2 -- "Grid" --> W4["Paint the calendar"]
    W3 --> W5[/"Show the numbers"/]
    W4 --> W5
    W5 --> LOOP

    K1[("Read the tasks")] --> K2["Apply the priority rules"]
    K2 --> K3{"Filter changed"}
    K3 -- "Yes" --> K1
    K3 -- "No" --> K4[/"Show the cards"/]
    K4 --> K5{"Done or deleted"}
    K5 -- "Yes" --> K6[("Write the new state")]
    K6 --> K1
    K5 -- "No" --> LOOP

    LOOP((A))
```

### Inside the note, PDF and settings pages

```mermaid
%%{init: {"flowchart": {"nodeSpacing": 24, "rankSpacing": 38, "wrappingWidth": 150}} }%%
flowchart TD
    N(("Catatan")) --> N1
    D(("Alat PDF")) --> D1
    G(("Pengaturan")) --> G1

    N1[/"Type a note"/] --> N2{"Save pressed"}
    N2 -- "No" --> N1
    N2 -- "Yes" --> N3[("Insert the note")]
    N3 --> N4[/"Pop in the card"/]
    N4 --> N6{"Note swiped"}
    N6 -- "Yes" --> N7["Offer the undo toast"]
    N7 --> LOOP
    N6 -- "No" --> LOOP

    D1[/"Drop the files"/] --> D2{"Merge or convert"}
    D2 -- "Merge" --> D3[["Merge worker"]]
    D2 -- "Convert" --> D7[["Convert worker"]]
    D3 --> D4{"Under target size"}
    D7 --> D4
    D4 -- "No" --> D5["Raise the compression"]
    D5 --> D2
    D4 -- "Yes" --> D6[/"Write the output"/]
    D6 --> LOOP

    G1[/"Change a setting"/] --> G2{"What changed"}
    G2 -- "Look" --> G3["Repolish and repaint"]
    G2 -- "Key" --> G4[("Rewrite one env line")]
    G2 -- "Travel" --> G5["Clear cache, refresh"]
    G2 -- "Sync" --> G6[["Run SyncService"]]
    G3 --> G7[/"Repaint the pages"/]
    G4 --> G7
    G5 --> G7
    G6 --> G7
    G7 --> LOOP

    LOOP((A))
```

The request path for anything that talks to a model is the same shape every time, which is what keeps the
interface responsive while a model is thinking or a server is booting.

```mermaid
sequenceDiagram
    actor U as User
    participant W as MainWindow
    participant K as Worker thread
    participant O as Provider
    participant D as SQLite

    U->>W: Clicks Saran lain
    W->>W: Show the skeleton, keep the card height
    W->>K: Start worker with a context prompt
    K->>O: Boot the local server if needed, then send the prompt
    O-->>K: Titles, durations and reasons
    K-->>W: finished_recommendations, delivered as a queued signal
    W->>W: Validate against the task list, drop duplicates
    W->>D: Cache the accepted set
    W-->>U: Three rows, each one addable to the to do list
```

State survives a restart. The refreshed travel estimates, the accepted suggestions, the chat history, the
active palette and the background effect all live in the database or in `.env`, so closing the window and
opening it again does not spend the routing quota a second time.

---

## Project layout

```text
SmartPlaner/
├── main.py                     Entry point: env loading, OpenGL format, window show
├── requirements.txt            Pinned runtime and test dependencies
├── .env.example                Every supported key, documented and empty
├── app/
│   ├── config.py               Environment keys, masking and validation helpers
│   ├── models/                 Task, Location, ScratchNote dataclasses
│   ├── repositories/           SQLite access: tasks, locations, todos, notes, cache
│   ├── services/               Task CRUD and the priority rules on top of it
│   ├── sync/                   iCalendar sources and the read only sync service
│   ├── travel/                 Travel planner and the HERE provider
│   ├── ai/                     Context builder, Ollama and Gemini adapters, suggestions
│   ├── pdf_tools/              Merge, convert and compress service plus its worker
│   └── ui/
│       ├── main_window.py      MainWindow, the six pages and the build_application factory
│       ├── theme.py            Palettes, tokens and the generated stylesheet
│       ├── gradient_ascii_bg.py  GPU ASCII background with three effects
│       ├── scratchpad_page.py  Catatan Kilat editor and note cards
│       ├── pdf_tools_page.py   Drop queue and output controls
│       ├── schedule_dialog.py  Weekly entry editor with the location picker
│       ├── map_dialog.py       Pin on map dialog over Leaflet
│       ├── call_chip.py        Progress chip for long running work
│       ├── swipe_toast.py      Swipe to delete with an undo action
│       ├── card_pop_anim.py    Pop in animation for new cards
│       ├── page_reveal.py      Page transition stack
│       └── smooth_scroll.py    Momentum scrolling area
├── assets/                     SVG glyphs, the brand mark and the wordmark
├── data/                       Runtime state: SQLite, schedule.json, logs (git ignored)
├── docs/                       README screenshots and the rendered icon
└── tests/                      pytest suite for repositories, services and UI wiring
```

---

## Getting started

Python 3.11 or newer is required (3.13 is what the project is developed against). Windows x64 is the
reference platform.

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python main.py
```

The first launch creates `data/smartplaner.sqlite3` and opens on the **Hari ini** page. Nothing else is
needed: with no key configured the app runs in local demo mode and every page still works.

Optional services:

| Want | Do this |
| --- | --- |
| Local AI answers | Install Ollama, pull a model, then enable it in **Pengaturan > API & AI** |
| Cloud AI answers | Paste a Google Gemini API key in the same tab |
| Real travel times | Paste a HERE Maps REST key in **Pengaturan > Perjalanan** |
| Course deadlines | Paste a Moodle iCalendar export URL in **Pengaturan > Sinkronisasi** |

---

## Configuration

Settings are read from `.env` at start and written back when you change them in the app. Copy
`.env.example` to `.env` before your first run. The main keys:

| Key | Meaning |
| --- | --- |
| `SMARTPLANER_MOODLE_ICAL_URL` | Read only iCalendar feed for course deadlines |
| `SMARTPLANER_GEMINI_API_KEY` | Google Gemini key for cloud answers |
| `SMARTPLANER_LOCAL_LLM_ENABLED` | Use Ollama instead of Gemini |
| `SMARTPLANER_OLLAMA_URL` | Where the local server lives, default `http://127.0.0.1:11434` |
| `SMARTPLANER_OLLAMA_MODEL` | Model name used for chat and suggestions |
| `SMARTPLANER_OLLAMA_IDLE_MINUTES` | How long the app waits before stopping a server it started |
| `SMARTPLANER_HERE_API_KEY` | HERE Routing v8 and Geocoding v1 key |
| `SMARTPLANER_TRAVEL_MODE` | Default mode: Motor, Mobil, Kaki or Transit |
| `SMARTPLANER_PREP_MINUTES` | Time spent getting ready before leaving |
| `SMARTPLANER_TRAVEL_BUFFER` | Safety minutes added to every trip |
| `SMARTPLANER_ARRIVAL_BUFFER` | Minutes you want to be there early |
| `SMARTPLANER_SYNC_INTERVAL_HOURS` | How often the iCalendar feed is polled |
| `SMARTPLANER_SYNC_WINDOW_DAYS` | How far ahead the feed is fetched |
| `SMARTPLANER_THEME` | Palette name, for example `nudo-ungu` |
| `SMARTPLANER_THEME_MODE` | `dark`, `light`, or follow Windows |
| `SMARTPLANER_BACKGROUND_EFFECT` | `horizon`, `pinch` or `rise` |
| `SMARTPLANER_PDF_MODE` | Merge or convert for the PDF tools |
| `SMARTPLANER_PDF_TARGET_MB` | Target size for compression |

`app/config.py` is the authoritative list. Values written back to `.env` keep every unrelated line in the
file intact.

---

## Privacy

- Tasks, notes, chat history and caches stay in `data/smartplaner.sqlite3` on your machine.
- `.env` is git ignored because it holds keys and the private feed URL. Secrets are masked in the UI and
  never written to a log.
- The prompt sent to a model contains the date, a task summary and the schedule only. API keys, feed URLs,
  SQL and raw descriptions are not part of it.
- Network calls happen only for the feature you asked for: a feed sync, a travel refresh, or one chat
  message. Travel results are cached so the routing quota is spent once per route.

---

## Tests

```bash
pytest -q
```

The suite under `tests/` covers the repositories, the priority rules, the iCalendar sync, the travel
provider, the PDF service, the theme tokens and the UI wiring. On a machine without a display, export
`QT_QPA_PLATFORM=offscreen` first so the widget tests can build a window with no compositor behind it.

---

## Tech stack

| Layer | Choice |
| --- | --- |
| Language | Python 3.11+ |
| UI toolkit | PyQt6 with Qt WebEngine for the map picker |
| Rendering | Qt stylesheet tokens plus a QOpenGLWidget background |
| Storage | SQLite through thin repository classes |
| HTTP | httpx |
| Calendar | icalendar |
| AI | Ollama over HTTP, or the official `google-genai` SDK |
| PDF | PyMuPDF, with Pillow for image handling |
| Tests | pytest |

---

## License

Distributed under the **GNU General Public License v3.0**. See [LICENSE](LICENSE) for the full text.
# Nudo
