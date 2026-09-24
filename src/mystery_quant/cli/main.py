"""Command-line entry points for the mystery_quant platform."""

from __future__ import annotations

import typer

from mystery_quant.cli.data_workflows import register_data_workflow_commands
from mystery_quant.cli.dataset_workflows import register_dataset_workflow_commands
from mystery_quant.cli.model_workflows import register_model_workflow_commands
from mystery_quant.cli.platform_workflows import register_platform_workflow_command
from mystery_quant.cli.presentation import configure_cli_logging
from mystery_quant.cli.research_workflows import register_research_commands
from mystery_quant.cli.swing_workflows import register_swing_workflow_commands

app = typer.Typer(help="A-share quantitative research platform.")
data_app = typer.Typer(help="Raw-only data operations.")
dataset_app = typer.Typer(help="Platform CSV dataset operations.")
model_app = typer.Typer(help="Platform ranking model operations.")
research_app = typer.Typer(help="Offline research operations.")
swing_app = typer.Typer(help="Independent short-swing rule operations.")
app.add_typer(data_app, name="data")
app.add_typer(dataset_app, name="dataset")
app.add_typer(model_app, name="model")
app.add_typer(research_app, name="research")
app.add_typer(swing_app, name="swing")


@app.callback()
def configure_logging() -> None:
    """Configure console logging for CLI commands."""
    configure_cli_logging()


register_data_workflow_commands(data_app)
register_dataset_workflow_commands(dataset_app)
register_model_workflow_commands(model_app)
register_platform_workflow_command(app)
register_research_commands(research_app)
register_swing_workflow_commands(swing_app)


if __name__ == "__main__":
    app()
