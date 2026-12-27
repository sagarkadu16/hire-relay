"""The release script, with a pretend AWS."""

import json

import pytest

from infra import release

OLD, NEW = "a" * 40, "b" * 40
FOUND = {
    "Cluster": "cluster",
    "TaskDefinition": "task:1",
    "Subnets": "one,two",
    "SecurityGroup": "group",
    "LogGroup": "logs",
    "AppUrl": "https://example.cloudfront.net",
}


class FakeAws:
    def __init__(self):
        self.calls, self.uploaded, self.exit_code = [], {OLD, NEW}, 0
        self.versions = {release.MIGRATIONS: OLD, release.APP: OLD}

    def __call__(self, *arguments):
        match arguments[:2]:
            case ("ecr", "batch-get-image"):
                tag = next(a for a in arguments if a.startswith("imageTag="))
                return [{}] if tag.removeprefix("imageTag=") in self.uploaded else []
            case ("cloudformation", "update-stack"):
                stack = arguments[arguments.index("--stack-name") + 1]
                assert "--use-previous-template" in arguments
                self.versions[stack] = arguments[arguments.index("--parameters") + 1][-40:]
                self.calls.append(f"update {stack}")
            case ("ecs", "run-task"):
                overrides = json.loads(arguments[arguments.index("--overrides") + 1])
                [container] = overrides["containerOverrides"]
                self.calls.append(" ".join(container.get("command", ["migrate"])))
                return {"tasks": [{"taskArn": "arn"}], "failures": []}
            case ("ecs", "describe-tasks"):
                return {"tasks": [{"containers": [{"exitCode": self.exit_code}]}]}
        return {}

    def describe(self, stack):
        tag = {"ParameterKey": "ImageTag", "ParameterValue": self.versions[stack]}
        return {"Parameters": [tag]}


@pytest.fixture
def fake(monkeypatch):
    fake = FakeAws()
    monkeypatch.setattr(release, "aws", fake)
    monkeypatch.setattr(release, "describe", fake.describe)
    monkeypatch.setattr(release, "outputs", lambda stack: FOUND)
    monkeypatch.setattr(release, "current_commit", lambda: NEW)
    return fake


def test_the_database_is_prepared_before_the_new_code_starts(fake):
    release.deploy()
    assert fake.calls == [f"update {release.MIGRATIONS}", "migrate", f"update {release.APP}"]
    assert fake.versions[release.APP] == NEW


def test_a_failed_migration_leaves_the_old_code_running(fake):
    fake.exit_code = 1
    with pytest.raises(SystemExit, match="failed"):
        release.deploy()
    assert fake.versions[release.APP] == OLD


def test_nothing_changes_when_an_image_is_missing(fake):
    fake.uploaded = {OLD}
    with pytest.raises(SystemExit, match="Run push first"):
        release.deploy()
    assert not fake.calls


def test_a_rollback_changes_the_app_and_not_the_database(fake, monkeypatch):
    fake.versions = dict.fromkeys(fake.versions, NEW)
    monkeypatch.setattr(release, "run", lambda *command: OLD)
    release.rollback("aaaaaaa")
    assert fake.calls == [f"update {release.APP}"]
    assert fake.versions == {release.MIGRATIONS: NEW, release.APP: OLD}
