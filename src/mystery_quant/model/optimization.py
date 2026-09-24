"""Bounded temporal optimization for the platform ranking model."""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

import pandas as pd

from mystery_quant.model.backend import RankingTrainingResult
from mystery_quant.model.contract import ModelRecipe, stage_one_recipes, stage_two_recipes
from mystery_quant.model.data import TemporalFold
from mystery_quant.model.evaluation import evaluate_rankings, paired_bootstrap_lower_bound
from mystery_quant.selection.dataset_contract import FEATURE_COLUMNS
from mystery_quant.utils.adaptive_memory import AdaptiveChunkConfig, read_csv_adaptive

_PRIMARY_METRIC = "opening_gate_precision_at_10"
_TIE_BREAK_METRICS = ("precision_at_10", "top50_recall", "ndcg_at_50")
_INELIGIBLE_SEALED_METRIC = "ineligible_sealed_top10_ratio"
_GROWTH_RECALL_METRIC = "growth_board_top50_recall"


class TuningSession(Protocol):
    """Backend session that reuses one constructed ranking dataset."""

    def prepare_fold(self, fold: TemporalFold, *, stage: str) -> int:
        """Construct and retain one active fold."""

    def train_active_fold(
        self,
        recipe: ModelRecipe,
        *,
        show_progress: bool,
    ) -> RankingTrainingResult:
        """Train one recipe using the active fold."""

    def release_fold(self) -> None:
        """Release the active fold datasets."""

    def train_outer(
        self,
        recipe: ModelRecipe,
        *,
        show_progress: bool,
    ) -> RankingTrainingResult:
        """Train the selected recipe on the outer training window."""


@dataclass(frozen=True)
class OptimizationTrial:
    """One recipe evaluated on one temporal fold."""

    recipe_id: str
    fold_id: str
    best_iteration: int
    elapsed_seconds: float
    report: Mapping[str, object]
    training_history: Mapping[str, Mapping[str, tuple[float, ...]]]

    def as_dict(self) -> dict[str, object]:
        """Return a JSON-compatible trial record."""
        return {
            "recipe_id": self.recipe_id,
            "fold_id": self.fold_id,
            "best_iteration": self.best_iteration,
            "elapsed_seconds": self.elapsed_seconds,
            "report": dict(self.report),
            "training_history": {
                dataset: {metric: list(values) for metric, values in metrics.items()}
                for dataset, metrics in self.training_history.items()
            },
        }


@dataclass(frozen=True)
class RecipeAssessment:
    """Aggregate inner-fold evidence for one recipe."""

    recipe: ModelRecipe
    primary_metric: float
    precision_at_10: float
    top50_recall: float
    ndcg_at_50: float
    ineligible_sealed_top10_ratio: float
    growth_board_top50_recall: float
    fold_wins: int
    bootstrap_lower_bound: float
    is_eligible: bool

    def as_dict(self) -> dict[str, object]:
        """Return a JSON-compatible aggregate assessment."""
        return {
            "recipe": self.recipe.as_dict(),
            "primary_metric": self.primary_metric,
            "precision_at_10": self.precision_at_10,
            "top50_recall": self.top50_recall,
            "ndcg_at_50": self.ndcg_at_50,
            "ineligible_sealed_top10_ratio": self.ineligible_sealed_top10_ratio,
            "growth_board_top50_recall": self.growth_board_top50_recall,
            "fold_wins": self.fold_wins,
            "bootstrap_lower_bound": self.bootstrap_lower_bound,
            "is_eligible": self.is_eligible,
        }


@dataclass(frozen=True)
class OptimizationOutcome:
    """Selected inner-fold recipe and complete bounded-search evidence."""

    baseline_recipe: ModelRecipe
    stage_one_winner: ModelRecipe
    selected_recipe: ModelRecipe
    trials: tuple[OptimizationTrial, ...]
    assessments: tuple[RecipeAssessment, ...]

    @property
    def has_improving_candidate(self) -> bool:
        """Return whether inner folds selected a non-baseline recipe."""
        return self.selected_recipe.recipe_id != self.baseline_recipe.recipe_id

    def as_dict(self) -> dict[str, object]:
        """Return the persisted optimization evidence."""
        return {
            "primary_metric": _PRIMARY_METRIC,
            "baseline_recipe": self.baseline_recipe.as_dict(),
            "stage_one_winner": self.stage_one_winner.as_dict(),
            "selected_recipe": self.selected_recipe.as_dict(),
            "has_improving_candidate": self.has_improving_candidate,
            "trials": [trial.as_dict() for trial in self.trials],
            "assessments": [assessment.as_dict() for assessment in self.assessments],
        }


class TemporalModelOptimizer:
    """Run twelve predefined recipes on three expanding temporal folds."""

    def __init__(
        self,
        session: TuningSession,
        folds: Sequence[TemporalFold],
        *,
        progress_callback: Callable[[str], None] | None = None,
        show_progress: bool = True,
    ) -> None:
        """Initialize the fixed recipe search over prepared temporal folds.

        Args:
            session: Tuning session that owns fold resource lifetimes.
            folds: Expanding temporal folds available to each recipe.
            progress_callback: Optional callback for trial progress messages.
            show_progress: Whether the backend may display training progress.

        """
        self.session = session
        self.folds = tuple(folds)
        self.progress_callback = progress_callback or (lambda message: None)
        self.show_progress = show_progress

    def run(self) -> OptimizationOutcome:
        """Evaluate the fixed two-stage search without using the outer window."""
        stage_one = stage_one_recipes()
        total = len(stage_one) + len(stage_two_recipes(stage_one[0]))
        trials = list(self._run_recipes(stage_one, start_index=1, total=total, stage="stage_one"))
        baseline = stage_one[0]
        stage_one_assessments = _assess_recipes(stage_one, trials, baseline, self.folds)
        stage_one_winner = _select_recipe(stage_one_assessments, baseline)

        stage_two = stage_two_recipes(stage_one_winner)
        trials.extend(
            self._run_recipes(
                stage_two,
                start_index=len(stage_one) + 1,
                total=total,
                stage="stage_two",
            )
        )
        all_recipes = (*stage_one, *stage_two)
        assessments = _assess_recipes(all_recipes, trials, baseline, self.folds)
        selected = _select_recipe(assessments, baseline)
        return OptimizationOutcome(
            baseline,
            stage_one_winner,
            selected,
            tuple(trials),
            tuple(assessments),
        )

    def _run_recipes(
        self,
        recipes: Sequence[ModelRecipe],
        *,
        start_index: int,
        total: int,
        stage: str,
    ) -> tuple[OptimizationTrial, ...]:
        trials: list[OptimizationTrial] = []
        for fold_index, fold in enumerate(self.folds, start=1):
            frame: pd.DataFrame | None = None
            try:
                prepare_started = time.monotonic()
                rows = self.session.prepare_fold(fold, stage=stage)
                prepare_elapsed = time.monotonic() - prepare_started
                self.progress_callback(
                    f"model-optimize-fold-prepare stage={stage} fold={fold.fold_id} "
                    f"rows={rows} elapsed_seconds={prepare_elapsed:.3f}"
                )
                frame = read_csv_adaptive(
                    fold.validation_rows_path,
                    config=AdaptiveChunkConfig(
                        min_units=2_048,
                        max_units=100_000,
                        initial_units=100_000,
                    ),
                )
                for recipe_offset, recipe in enumerate(recipes):
                    recipe_index = start_index + recipe_offset
                    self.progress_callback(
                        f"model-optimize recipe={recipe_index}/{total} "
                        f"recipe_id={recipe.recipe_id} "
                        f"fold={fold_index}/{len(self.folds)} "
                        f"train={fold.training_dates[0]}:{fold.training_dates[-1]} "
                        f"validation={fold.validation_dates[0]}:{fold.validation_dates[-1]}"
                    )
                    started = time.monotonic()
                    trained = self.session.train_active_fold(
                        recipe,
                        show_progress=self.show_progress,
                    )
                    prediction_started = time.monotonic()
                    scores = trained.model.predict(frame.loc[:, list(FEATURE_COLUMNS)])
                    prediction_seconds = time.monotonic() - prediction_started
                    evaluation_started = time.monotonic()
                    report = evaluate_rankings(frame, scores, include_diagnostics=False)
                    evaluation_seconds = time.monotonic() - evaluation_started
                    report["training_evidence"] = dict(trained.evidence)
                    report["feature_importance"] = list(trained.feature_importance)
                    report["timings"] = {
                        "fold_preparation_seconds": prepare_elapsed,
                        "prediction_seconds": prediction_seconds,
                        "evaluation_seconds": evaluation_seconds,
                    }
                    elapsed = time.monotonic() - started
                    model = _model_summary(report)
                    self.progress_callback(
                        f"model-optimize-fold recipe_id={recipe.recipe_id} fold={fold.fold_id} "
                        f"best_iteration={trained.best_iteration} elapsed_seconds={elapsed:.1f} "
                        f"opening_gate_p10={_as_float(model[_PRIMARY_METRIC]):.6f} "
                        f"p10={_as_float(model['precision_at_10']):.6f} "
                        f"top50_recall={_as_float(model['top50_recall']):.6f} "
                        f"ndcg50={_as_float(model['ndcg_at_50']):.6f} "
                        f"ineligible_sealed_top10="
                        f"{_as_float(model[_INELIGIBLE_SEALED_METRIC]):.6f} "
                        f"growth_top50_recall={_as_float(model[_GROWTH_RECALL_METRIC]):.6f}"
                    )
                    trials.append(
                        OptimizationTrial(
                            recipe.recipe_id,
                            fold.fold_id,
                            trained.best_iteration,
                            elapsed,
                            report,
                            trained.evaluation_history,
                        )
                    )
                    del scores, trained
            finally:
                frame = None
                self.session.release_fold()
        return tuple(trials)


def _assess_recipes(
    recipes: Sequence[ModelRecipe],
    trials: Sequence[OptimizationTrial],
    baseline: ModelRecipe,
    folds: Sequence[TemporalFold],
) -> list[RecipeAssessment]:
    by_key = {(trial.recipe_id, trial.fold_id): trial for trial in trials}
    baseline_trials = [by_key[(baseline.recipe_id, fold.fold_id)] for fold in folds]
    baseline_daily = _combined_daily(baseline_trials)
    baseline_ineligible = _daily_mean(baseline_daily, _INELIGIBLE_SEALED_METRIC)
    baseline_growth_recall = _daily_mean(baseline_daily, _GROWTH_RECALL_METRIC)
    assessments: list[RecipeAssessment] = []
    for recipe in recipes:
        recipe_trials = [by_key[(recipe.recipe_id, fold.fold_id)] for fold in folds]
        daily = _combined_daily(recipe_trials)
        fold_wins = len(
            [
                candidate
                for candidate, reference in zip(recipe_trials, baseline_trials, strict=True)
                if _trial_metric(candidate, _PRIMARY_METRIC)
                > _trial_metric(reference, _PRIMARY_METRIC)
            ]
        )
        lower_bound = paired_bootstrap_lower_bound(
            daily,
            baseline_daily,
            _PRIMARY_METRIC,
        )
        ineligible_sealed = _daily_mean(daily, _INELIGIBLE_SEALED_METRIC)
        growth_recall = _daily_mean(daily, _GROWTH_RECALL_METRIC)
        assessments.append(
            RecipeAssessment(
                recipe=recipe,
                primary_metric=_daily_mean(daily, _PRIMARY_METRIC),
                precision_at_10=_daily_mean(daily, "precision_at_10"),
                top50_recall=_daily_mean(daily, "top50_recall"),
                ndcg_at_50=_daily_mean(daily, "ndcg_at_50"),
                ineligible_sealed_top10_ratio=ineligible_sealed,
                growth_board_top50_recall=growth_recall,
                fold_wins=fold_wins,
                bootstrap_lower_bound=lower_bound,
                is_eligible=(
                    recipe.recipe_id != baseline.recipe_id
                    and fold_wins >= 2
                    and lower_bound > 0.0
                    and ineligible_sealed <= baseline_ineligible
                    and growth_recall >= baseline_growth_recall
                ),
            )
        )
    return assessments


def _select_recipe(
    assessments: Sequence[RecipeAssessment],
    baseline: ModelRecipe,
) -> ModelRecipe:
    eligible = [assessment for assessment in assessments if assessment.is_eligible]
    if not eligible:
        return baseline
    selected = max(
        eligible,
        key=lambda item: (
            item.primary_metric,
            item.precision_at_10,
            item.top50_recall,
            item.ndcg_at_50,
            item.growth_board_top50_recall,
            -item.ineligible_sealed_top10_ratio,
            item.recipe.recipe_id,
        ),
    )
    return selected.recipe


def _combined_daily(trials: Sequence[OptimizationTrial]) -> list[dict[str, object]]:
    result: list[dict[str, object]] = []
    for trial in trials:
        daily = trial.report.get("daily")
        if not isinstance(daily, list) or any(not isinstance(item, dict) for item in daily):
            raise ValueError("optimization trial daily metrics are invalid")
        result.extend(daily)
    return result


def _trial_metric(trial: OptimizationTrial, name: str) -> float:
    return _as_float(_model_summary(trial.report)[name])


def _model_summary(report: Mapping[str, object]) -> Mapping[str, object]:
    model = report.get("model")
    if not isinstance(model, dict):
        raise ValueError("optimization trial model metrics are invalid")
    return model


def _daily_mean(daily: Sequence[dict[str, object]], name: str) -> float:
    if not daily:
        return 0.0
    return sum(_as_float(item[name]) for item in daily) / len(daily)


def _as_float(value: object) -> float:
    if not isinstance(value, int | float) or isinstance(value, bool):
        raise ValueError("optimization metric is invalid")
    return float(value)
