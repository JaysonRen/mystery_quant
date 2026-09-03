"""mystery_quant CLI。"""

from __future__ import annotations

import typer

from mystery_quant.cli.data_workflows import register_data_workflow_commands
from mystery_quant.cli.platform_workflows import register_platform_workflow_command

app = typer.Typer(help="A-share quantitative research platform.")
data_app = typer.Typer(help="Raw-only data operations.")
app.add_typer(data_app, name="data")
register_data_workflow_commands(data_app)
register_platform_workflow_command(app)


if __name__ == "__main__":
    app()
