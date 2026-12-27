"""The agent calls: what each role reads, runs and returns."""

from dataclasses import dataclass
from pathlib import Path

from factory import prompts
from factory.agent import Agent, Answer
from factory.models import Review, ReviewPlan, Scores, Spec, State, WorkerReport
from factory.settings import Settings, find_repo


@dataclass(frozen=True)
class Roles:
    """Only the worker gets commands, so the other calls just read."""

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

    def analyst_scores(self, state: State, note: str) -> Answer[Scores]:
        repo, folder = Path(state.repo), state.folder
        return self.agent(
            prompts.scores_prompt(
                state.current_spec,
                self.rules(repo, folder),
                [f.text for f in state.findings],
                note,
            ),
            Scores,
            model=self.settings.models.analyst,
            folder=folder,
            repo=repo,
        )

    def worker(self, state: State) -> Answer[WorkerReport]:
        repo, folder, spec = Path(state.repo), state.folder, state.current_spec
        return self.agent(
            prompts.worker_prompt(
                state.request,
                spec,
                self.rules(repo, folder),
                state.feedback,
                state.accepted_findings,
            ),
            WorkerReport,
            model=self.settings.models.worker,
            folder=folder,
            repo=repo,
            commands=spec.commands,
        )

    def tester(self, state: State, diff: str) -> Answer[Review]:
        repo, folder = Path(state.repo), state.folder
        return self.agent(
            prompts.tester_prompt(state.current_spec, self.rules(repo, folder), diff),
            Review,
            model=self.settings.models.tester,
            folder=folder,
            repo=repo,
        )

    def reviewer(self, state: State, diff: str) -> Answer[ReviewPlan]:
        return self.agent(
            prompts.reviewer_prompt(state.current_spec, diff),
            ReviewPlan,
            model=self.settings.models.reviewer,
            folder=state.folder,
            repo=Path(state.repo),
        )
