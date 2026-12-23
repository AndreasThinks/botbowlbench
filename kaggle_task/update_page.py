"""Writes page.md to the task's public Kaggle page: python kaggle_task/update_page.py (needs KAGGLE_API_TOKEN).

Kaggle keeps the text per task version, so run it again after every push. The pictures are loaded from this repo.
"""
from pathlib import Path

from google.protobuf.field_mask_pb2 import FieldMask
from kaggle.api.kaggle_api_extended import KaggleApi
from kagglesdk.benchmarks.types.benchmark_tasks_api_service import ApiBenchmarkTaskSlug, ApiUpdateBenchmarkTaskRequest

TASK = "bot-bowl-league"

if __name__ == "__main__":
    request = ApiUpdateBenchmarkTaskRequest()
    request.slug = ApiBenchmarkTaskSlug()
    request.slug.task_slug = TASK
    request.description = Path(__file__).with_name("page.md").read_text(encoding="utf-8")
    request.update_mask = FieldMask(paths=["description"])
    api = KaggleApi()
    api.authenticate()
    with api.build_kaggle_client() as kaggle:
        task = kaggle.benchmarks.benchmark_tasks_api_client.update_benchmark_task(request).task
    print(f"Page text of {TASK} is now {len(task.description)} characters.")
