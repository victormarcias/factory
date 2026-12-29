"""The agent calls: what each role reads, runs and returns."""

from dataclasses import dataclass
from pathlib import Path

from factory import prompts
from factory.agent import Agent, Answer, Script
from factory.models import (
    RepoCommand,
    Review,
    Spec,
    State,
    SuiteReport,
    Verdicts,
    WorkerReport,
)
from factory.settings import Settings, find_repo


@dataclass(frozen=True)
class Roles:
    """The worker gets commands and the tester its script. The rest just read."""

    settings: Settings
    root: Path
    agent: Agent

    def prototypes_repo(self) -> Path:
        return find_repo(self.root, self.settings.prototypes_repo)

    def home_repo(self, state: State) -> Path:
        """The repo that the analyst reads to write the spec."""
        if state.requested_repo:
            return find_repo(self.root, state.requested_repo)
        return self.prototypes_repo()

    def rules(self, repo: Path, folder: Path) -> str:
        shared = self.settings.rules_file
        return prompts.rules(repo, folder, self.root / shared if shared else None)

    def analyst_spec(
        self, state: State, previous: Spec | None, note: str
    ) -> Answer[Spec]:
        home = self.home_repo(state)
        return self.agent(
            prompts.analyst_prompt(
                state.request,
                self.settings.prototypes_dir,
                self.rules(home, home),
                has_repo=bool(state.requested_repo),
                previous=previous,
                note=note,
            ),
            Spec,
            model=self.settings.models.analyst,
            folder=home,
            repo=home,
        )

    def reviewer_verdicts(self, state: State, diff: str, note: str) -> Answer[Verdicts]:
        repo, folder = Path(state.repo), state.folder
        return self.agent(
            prompts.verdicts_prompt(
                state.current_spec,
                self.rules(repo, folder),
                diff,
                state.findings,
                state.left,
                note,
                state.broken,
            ),
            Verdicts,
            model=self.settings.models.reviewer,
            folder=folder,
            repo=repo,
        )

    def tester(
        self, state: State, script: Script, missing: list[RepoCommand]
    ) -> Answer[SuiteReport]:
        scope = state.test_scope
        return self.agent(
            prompts.tester_prompt(scope, script.command, missing),
            SuiteReport,
            model=self.settings.models.tester,
            folder=scope,
            repo=scope,
            script=script,
        )

    def worker(self, state: State) -> Answer[WorkerReport]:
        repo, folder, spec = Path(state.repo), state.folder, state.current_spec
        return self.agent(
            prompts.worker_prompt(
                state.request,
                spec,
                self.rules(repo, folder),
                state.feedback,
                state.pending_findings,
                state.tests,
                state.repo_folder,
                state.broken,
            ),
            WorkerReport,
            model=self.settings.models.worker,
            folder=folder,
            repo=repo,
            commands=list(
                dict.fromkeys([*spec.commands, *(t.command for t in state.tests)])
            ),
        )

    def reviewer(self, state: State, diff: str) -> Answer[Review]:
        repo, folder = Path(state.repo), state.folder
        return self.agent(
            prompts.reviewer_prompt(
                state.current_spec, self.rules(repo, folder), diff, state.broken
            ),
            Review,
            model=self.settings.models.reviewer,
            folder=folder,
            repo=repo,
        )
