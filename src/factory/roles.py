"""The agent calls: what each role reads, runs and returns."""

from dataclasses import dataclass
from pathlib import Path

from factory import prompts
from factory.agent import Agent, Answer
from factory.models import PreReview, Spec, State, Verdicts, WorkerReport
from factory.permissions import SKILLS
from factory.settings import Settings, find_repo


@dataclass(frozen=True)
class Roles:
    """Only the worker gets domains, so the other calls just read."""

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
                first=state.first_review,
            ),
            Verdicts,
            model=self.settings.models.reviewer,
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
                state.pending_findings,
            ),
            WorkerReport,
            model=self.settings.models.worker,
            folder=folder,
            repo=repo,
            domains=self.settings.allowed_domains,
            skills=any(f"{SKILLS}/" in criterion for criterion in spec.criteria),
        )

    def pre_review(self, state: State, diff: str) -> Answer[PreReview]:
        repo, folder = Path(state.repo), state.folder
        rules = self.rules(repo, folder)
        return self.agent(
            prompts.pre_review_prompt(state.current_spec, rules, diff),
            PreReview,
            model=self.settings.models.reviewer,
            folder=folder,
            repo=repo,
            effort="low",
        )
