from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from icalendar import Calendar, Event

from app.repositories.task_repository import TaskRepository
from app.models.task import Task, TaskStatus
from app.sync.models import ExternalTask
from app.sync.service import SyncService
from app.sync.sources import ICalSource, MockTaskSource
from app.sync.sources import redact_url
from app.ui.main_window import clean_task_description, format_due

JAKARTA = ZoneInfo("Asia/Jakarta")


def make_calendar() -> bytes:
    calendar = Calendar()
    calendar.add("prodid", "-//SmartPlaner tests//")
    calendar.add("version", "2.0")
    for uid, summary, start in (
        ("a", "Kuis Basis Data", datetime(2026, 10, 26, 1, 0, tzinfo=ZoneInfo("UTC"))),
        ("b", "Tugas Algoritma", datetime(2026, 10, 27, 8, 0, tzinfo=JAKARTA)),
        ("a", "Kuis Basis Data (updated)", datetime(2026, 10, 26, 1, 0, tzinfo=ZoneInfo("UTC"))),
    ):
        event = Event()
        event.add("uid", uid)
        event.add("summary", summary)
        event.add("description", "Detail tugas")
        event.add("categories", "Basis Data")
        event.add("dtstart", start)
        calendar.add_component(event)
    return calendar.to_ical()


def make_metadata_calendar() -> bytes:
    calendar = Calendar()
    calendar.add("prodid", "-//SmartPlaner metadata tests//")
    calendar.add("version", "2.0")
    timed = Event()
    timed.add("uid", "assignment-1")
    timed.add("summary", "Tugas 2. Control Flow is due")
    timed.add("categories", "Pemrograman Lanjut")
    timed.add("description", r"Kirim melalui Moodle sebelum batas waktu.\nStatus: submitted")
    timed.add("dtstart", datetime(2026, 10, 27, 16, 59, tzinfo=ZoneInfo("UTC")))
    timed.add("url", "https://moodle.example.test/mod/assign/view.php?id=fixture")
    timed.add("status", "COMPLETED")
    calendar.add_component(timed)
    all_day = Event()
    all_day.add("uid", "quiz-1")
    all_day.add("summary", "Quiz.05 akan berakhir")
    all_day.add("class", "Basis Data")
    all_day.add("dtstart", datetime(2026, 10, 29).date())
    calendar.add_component(all_day)
    return calendar.to_ical()


def test_ical_metadata_extracts_course_type_due_and_event_url():
    tasks = ICalSource.parse(make_metadata_calendar())

    assignment = tasks[0]
    quiz = tasks[1]
    assert assignment.course == "Pemrograman Lanjut"
    assert assignment.event_type == "assignment"
    assert assignment.due_at.hour == 23
    assert assignment.external_id == "assignment-1"
    assert assignment.url.startswith("https://moodle.example.test/mod/")
    assert assignment.source_status == "completed"
    assert "\\n" not in assignment.description
    assert quiz.course == "Basis Data"
    assert quiz.event_type == "quiz"
    assert quiz.is_all_day
    assert quiz.due_at.hour == 0


def test_ical_due_fallback_supports_dtend_trigger_and_course_text():
    calendar = Calendar()
    calendar.add("prodid", "-//SmartPlaner due tests//")
    calendar.add("version", "2.0")
    end_event = Event()
    end_event.add("uid", "end-only")
    end_event.add("summary", "Assignment: course fallback")
    end_event.add("dtend", datetime(2026, 10, 30, 15, 0, tzinfo=JAKARTA))
    calendar.add_component(end_event)
    trigger_event = Event()
    trigger_event.add("uid", "trigger")
    trigger_event.add("summary", "Agenda kelas")
    trigger_event.add("description", "Mata kuliah: Struktur Data")
    trigger_event.add("dtstart", datetime(2026, 10, 30, 8, 0, tzinfo=JAKARTA))
    trigger_event.add("trigger", timedelta(hours=4))
    calendar.add_component(trigger_event)

    tasks = {task.external_id: task for task in ICalSource.parse(calendar.to_ical())}

    assert tasks["end-only"].due_at.hour == 15
    assert tasks["end-only"].course == ""
    assert tasks["trigger"].course == "Struktur Data"
    assert tasks["trigger"].due_at.hour == 8


def test_due_formatting_uses_wib_and_relative_text():
    due = datetime(2026, 10, 27, 23, 59, tzinfo=JAKARTA)

    text, relative = format_due(due, datetime(2026, 10, 25, 12, 0, tzinfo=JAKARTA))

    assert text == "Selasa, 27 Oktober 2026, 23:59 WIB"
    assert relative == "2 hari lagi"


def test_task_description_escaped_newlines_are_compact():
    assert clean_task_description(r"Baris satu\nBaris dua\r\nBaris tiga") == (
        "Baris satu Baris dua Baris tiga"
    )


def test_ical_parser_normalizes_timezone_and_deduplicates():
    tasks = ICalSource.parse(make_calendar())

    assert len(tasks) == 2
    assert tasks[0].external_id == "a"
    assert tasks[0].title == "Kuis Basis Data (updated)"
    assert tasks[0].due_at.tzinfo == JAKARTA
    assert tasks[0].due_at.hour == 8


def test_malformed_calendar_event_isolated_and_url_redacted():
    calendar = Calendar()
    event = Event()
    event.add("uid", "valid")
    event.add("summary", "Valid task")
    event.add("dtstart", datetime(2026, 10, 28, 8, 0, tzinfo=JAKARTA))
    calendar.add_component(event)
    malformed = Event()
    malformed.add("summary", "Missing UID")
    calendar.add_component(malformed)

    tasks = ICalSource.parse(calendar.to_ical())

    assert [task.external_id for task in tasks] == ["valid"]
    assert "moodle.example" not in redact_url("https://moodle.example/private/feed.ics?token=secret")
    assert "<redacted-url>" in redact_url("https://moodle.example/private/feed.ics?token=secret")


def test_not_modified_feed_does_not_mark_existing_tasks_missing(tmp_path, monkeypatch):
    repository = TaskRepository(tmp_path / "tasks.sqlite3")
    source = ICalSource("https://moodle.example/private/feed.ics")
    service = SyncService(
        repository,
        MockTaskSource([ExternalTask("olu-1", "Kuis", due_at=datetime.now(JAKARTA) + timedelta(days=1))]),
    )
    service.sync()
    source_service = SyncService(repository, source)

    class Response:
        status_code = 304
        headers = {}

        def raise_for_status(self):
            return None

    monkeypatch.setattr("app.sync.sources.httpx.get", lambda *args, **kwargs: Response())
    result = source_service.sync()

    assert result.errors == 0
    assert result.missing == 0
    assert not repository.list_tasks()[0].missing_from_source


def test_sync_is_idempotent_and_preserves_manual_fields(tmp_path):
    repository = TaskRepository(tmp_path / "tasks.sqlite3")
    source = MockTaskSource(
        [
            ExternalTask(
                external_id="olu-1",
                title="Kuis OLU",
                course="Basis Data",
                due_at=datetime.now(JAKARTA),
            )
        ]
    )
    service = SyncService(repository, source)

    first = service.sync()
    second = service.sync()
    task = repository.list_tasks()[0]

    assert first.added == 1
    assert second.unchanged == 1
    assert task.source == "olu"
    assert task.external_id == "olu-1"
    assert task.course == "Basis Data"
    assert task.event_type == "event"
    assert task.priority_source == "auto"
    assert task.priority == 1
    assert not task.missing_from_source


def test_missing_task_reappears_without_deletion(tmp_path):
    repository = TaskRepository(tmp_path / "tasks.sqlite3")
    due = datetime.now(JAKARTA) + timedelta(days=1)
    source = MockTaskSource([ExternalTask("olu-1", "Kuis OLU", due_at=due)])
    service = SyncService(repository, source)

    service.sync()
    source.tasks = []
    missing = service.sync()
    assert missing.missing == 1
    assert repository.list_tasks()[0].missing_from_source

    source.tasks = [ExternalTask("olu-1", "Kuis OLU", due_at=due)]
    service.sync()
    assert not repository.list_tasks()[0].missing_from_source


def test_manual_priority_override_is_preserved_by_sync(tmp_path):
    repository = TaskRepository(tmp_path / "tasks.sqlite3")
    due = datetime.now(JAKARTA) + timedelta(days=1)
    source = MockTaskSource([ExternalTask("olu-1", "Kuis OLU", due_at=due)])
    service = SyncService(repository, source)

    service.sync()
    task = repository.list_tasks()[0]
    repository.set_priority(task.id, 3, "manual")
    source.tasks = [ExternalTask("olu-1", "Kuis OLU updated", due_at=due)]
    service.sync()

    preserved = repository.list_tasks()[0]
    assert preserved.priority == 3
    assert preserved.priority_source == "manual"


def test_completed_auto_priority_is_preserved_on_later_sync(tmp_path):
    repository = TaskRepository(tmp_path / "tasks.sqlite3")
    due = datetime.now(JAKARTA) + timedelta(days=1)
    source = MockTaskSource([ExternalTask("olu-1", "Kuis OLU", due_at=due)])
    service = SyncService(repository, source)

    service.sync()
    task = repository.list_tasks()[0]
    repository.set_priority(task.id, 1, "auto")
    source.tasks = [
        ExternalTask("olu-1", "Kuis OLU", due_at=due, source_status="submitted")
    ]
    service.sync()

    assert repository.list_tasks()[0].priority == 1


def test_sync_preserves_user_completed_status(tmp_path):
    repository = TaskRepository(tmp_path / "tasks.sqlite3")
    due = datetime.now(JAKARTA) - timedelta(days=1)
    source = MockTaskSource([ExternalTask("olu-1", "Kuis OLU", due_at=due)])
    service = SyncService(repository, source)

    repository.add(
        Task(
            title="Kuis OLU",
            source="olu",
            external_id="olu-1",
            due_at=due,
            status=TaskStatus.DONE,
            priority_source="auto",
        )
    )
    service.sync()

    assert repository.list_tasks()[0].is_completed
