from app.repositories.task_repository import TaskRepository
from app.models.task import TaskStatus
from app.services.task_service import TaskService


def test_task_lifecycle(tmp_path):
    service = TaskService(TaskRepository(tmp_path / "tasks.sqlite3"))

    task = service.add_task("  Belajar PyQt6  ", priority=1)
    assert task.title == "Belajar PyQt6"
    assert service.list_tasks()[0].status is TaskStatus.TODO

    service.toggle_task(task)
    assert service.list_tasks()[0].status is TaskStatus.DONE

    service.toggle_task(task)
    assert service.list_tasks()[0].status is TaskStatus.TODO

    service.delete_task(task)
    assert service.list_tasks() == []


def test_empty_title_is_rejected(tmp_path):
    service = TaskService(TaskRepository(tmp_path / "tasks.sqlite3"))

    try:
        service.add_task("   ")
    except ValueError as error:
        assert "empty" in str(error).lower()
    else:
        raise AssertionError("Expected empty title to be rejected")


def test_added_task_is_persisted_with_priority(tmp_path):
    database = tmp_path / "tasks.sqlite3"
    service = TaskService(TaskRepository(database))

    created = service.add_task("Kirim laporan", description="Lampirkan PDF", priority=1)
    reloaded = TaskService(TaskRepository(database)).list_tasks()

    assert created.id is not None
    assert len(reloaded) == 1
    assert reloaded[0].title == "Kirim laporan"
    assert reloaded[0].description == "Lampirkan PDF"
    assert reloaded[0].priority == 1


def test_completed_status_persists_after_reload(tmp_path):
    database = tmp_path / "tasks.sqlite3"
    service = TaskService(TaskRepository(database))
    task = service.add_task("Task selesai")

    service.toggle_task(task)
    reloaded = TaskService(TaskRepository(database)).list_tasks()

    assert reloaded[0].is_completed
