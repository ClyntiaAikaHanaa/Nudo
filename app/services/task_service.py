"""Task application service."""

from datetime import datetime

from app.models.task import Task, TaskStatus
from app.repositories.task_repository import TaskRepository


class TaskService:
    """Validate task operations and delegate persistence to a repository."""

    def __init__(self, repository: TaskRepository) -> None:
        self.repository = repository

    def list_tasks(self) -> list[Task]:
        return self.repository.list_tasks()

    def add_task(
        self,
        title: str,
        description: str = "",
        priority: int = 2,
        due_at: datetime | None = None,
    ) -> Task:
        clean_title = title.strip()
        if not clean_title:
            raise ValueError("Task title cannot be empty.")
        if priority not in (1, 2, 3):
            raise ValueError("Priority must be between 1 and 3.")
        return self.repository.add(
            Task(
                title=clean_title,
                description=description.strip(),
                priority=priority,
                due_at=due_at,
                priority_source="manual",
            )
        )

    def toggle_task(self, task: Task) -> None:
        current = next(
            (item for item in self.repository.list_tasks() if item.id == task.id),
            task,
        )
        status = TaskStatus.TODO if current.is_completed else TaskStatus.DONE
        if current.id is not None:
            self.repository.set_status(current.id, status)

    def delete_task(self, task: Task) -> None:
        if task.id is not None:
            self.repository.delete(task.id)

    def keep_task(self, task: Task) -> None:
        if task.id is not None:
            self.repository.clear_missing(task.id)

    def change_priority(self, task: Task, priority: int) -> None:
        if task.id is not None:
            self.repository.set_priority(task.id, priority, "manual")
