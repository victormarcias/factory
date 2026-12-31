"""The agent calls: what each role reads, runs and returns."""

from dataclasses import dataclass
from pathlib import Path

from factory import prompts
from factory.agent import Agent, Answer
from factory.models import Review, Spec, State, Verdicts, WorkerReport
from factory.sandbox import Sandbox, scratch_folder
from factory.settings import Settings, find_repo


@dataclass(frozen=True)
class Roles:
    """Only the worker gets a sandbox, so the other calls just read."""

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
        self, state: State, clone: Path, previous: Spec | None, note: str
    ) -> Answer[Spec]:
        """`clone` is the one of the home repo."""
        return self.agent(
            prompts.analyst_prompt(
                state.request,
                self.settings.prototypes_dir,
                self.rules(clone, clone),
                has_repo=bool(state.requested_repo),
                previous=previous,
                note=note,
            ),
            Spec,
            model=self.settings.models.analyst,
            folder=clone,
            repo=clone,
        )

    def reviewer_verdicts(self, state: State, diff: str, note: str) -> Answer[Verdicts]:
        repo, folder = Path(state.clone), state.folder
        return self.agent(
            prompts.verdicts_prompt(
                state.current_spec,
                self.rules(repo, folder),
                diff,
                state.findings,
                state.left,
                note,
                first=state.first_review,
            ),
            Verdicts,
            model=self.settings.models.reviewer,
            folder=folder,
            repo=repo,
        )

    def worker(self, state: State) -> Answer[WorkerReport]:
        repo, folder, spec = Path(state.clone), state.folder, state.current_spec
        sandbox = Sandbox(
            clone=repo,
            scratch=scratch_folder(state.ticket),
            domains=self.settings.allowed_domains,
        )
        return self.agent(
            prompts.worker_prompt(
                state.request,
                spec,
                self.rules(repo, folder),
                state.feedback,
                state.pending_findings,
            ),
            WorkerReport,
            model=self.settings.models.worker,
            folder=folder,
            repo=repo,
            sandbox=sandbox,
        )

    def reviewer(self, state: State, diff: str) -> Answer[Review]:
        repo, folder = Path(state.clone), state.folder
        return self.agent(
            prompts.reviewer_prompt(state.current_spec, self.rules(repo, folder), diff),
            Review,
            model=self.settings.models.reviewer,
            folder=folder,
            repo=repo,
        )
