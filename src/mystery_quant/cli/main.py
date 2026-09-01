"""mystery_quant CLI。"""

from __future__ import annotations

import typer

from mystery_quant.cli.data_workflows import register_data_workflow_commands
from mystery_quant.cli.dataset_workflows import register_dataset_workflow_commands
from mystery_quant.cli.model_workflows import register_model_workflow_commands

app = typer.Typer(help="A-share raw market data tools.")
data_app = typer.Typer(help="Raw-only data operations.")
dataset_app = typer.Typer(help="Derived CSV dataset operations.")
model_app = typer.Typer(help="Limit-up ranking model operations.")
app.add_typer(data_app, name="data")
app.add_typer(dataset_app, name="dataset")
app.add_typer(model_app, name="model")
register_data_workflow_commands(data_app)
register_dataset_workflow_commands(dataset_app)
register_model_workflow_commands(model_app)


if __name__ == "__main__":
    app()
