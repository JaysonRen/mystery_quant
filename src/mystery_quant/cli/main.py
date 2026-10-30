"""Command-line entry points for the mystery_quant platform."""

from __future__ import annotations

import typer

from mystery_quant.cli.adaptive_short_workflows import register_adaptive_short_commands
from mystery_quant.cli.capital_growth_workflows import register_capital_growth_commands
from mystery_quant.cli.data_workflows import register_data_workflow_commands
from mystery_quant.cli.dataset_workflows import register_dataset_workflow_commands
from mystery_quant.cli.low_vol_workflows import register_low_vol_commands
from mystery_quant.cli.model_workflows import register_model_workflow_commands
from mystery_quant.cli.platform_workflows import register_platform_workflow_command
from mystery_quant.cli.presentation import configure_cli_logging
from mystery_quant.cli.research_workflows import register_research_commands
from mystery_quant.cli.reso_workflows import register_reso_commands
from mystery_quant.cli.surge_v2_workflows import register_surge_v2_commands
from mystery_quant.cli.swing_workflows import register_swing_workflow_commands
from mystery_quant.config import get_settings
from mystery_quant.notify.dingtalk import send_markdown

app = typer.Typer(help="A-share quantitative research platform.")
data_app = typer.Typer(help="Raw-only data operations.")
dataset_app = typer.Typer(help="Platform CSV dataset operations.")
model_app = typer.Typer(help="Platform ranking model operations.")
research_app = typer.Typer(help="Offline research operations.")
swing_app = typer.Typer(help="Independent short-swing rule operations.")
notify_app = typer.Typer(help="Explicit notification delivery.")
reso_app = typer.Typer(help="Independent reso strategy research.")
app.add_typer(data_app, name="data")
app.add_typer(dataset_app, name="dataset")
app.add_typer(model_app, name="model")
app.add_typer(research_app, name="research")
app.add_typer(swing_app, name="swing")
app.add_typer(notify_app, name="notify")
app.add_typer(reso_app, name="reso")


@app.callback()
def configure_logging() -> None:
    """Configure console logging for CLI commands."""
    configure_cli_logging()


register_data_workflow_commands(data_app)
register_dataset_workflow_commands(dataset_app)
register_model_workflow_commands(model_app)
register_platform_workflow_command(app)
register_research_commands(research_app)
register_surge_v2_commands(research_app)
register_adaptive_short_commands(research_app)
register_low_vol_commands(research_app)
register_capital_growth_commands(app, research_app)
register_swing_workflow_commands(swing_app)
register_reso_commands(reso_app)


@notify_app.command("dingtalk")
def notify_dingtalk(title: str, message: str) -> None:
    """Send one explicitly supplied Markdown message to the configured robot."""
    settings = get_settings()
    result = send_markdown(settings.dingtalk_webhook, settings.dingtalk_secret, title, message)
    typer.echo(f"dingtalk status={'sent' if result.sent else result.reason}")
    if not result.sent:
        raise typer.Exit(code=1)


if __name__ == "__main__":
    app()
