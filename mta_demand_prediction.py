#Regression

import importlib.util
import subprocess
import sys

libraries = {
    "numpy": "numpy",
    "pandas": "pandas",
    "matplotlib": "matplotlib",
    "sklearn": "scikit-learn",
    "pyarrow": "pyarrow",
    "joblib": "joblib"
}

for module, package in libraries.items():
    if importlib.util.find_spec(module) is None:
        subprocess.check_call([sys.executable, "-m", "pip", "install", package])
        print(f"Installed {package}")
    else:
        print(f"{package} already installed")

import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
import joblib
from sklearn.linear_model import ElasticNet
from sklearn.model_selection import PredefinedSplit, GridSearchCV
from sklearn.metrics import mean_squared_error
from sklearn.preprocessing import OneHotEncoder, StandardScaler
from sklearn.pipeline import Pipeline
from sklearn.compose import ColumnTransformer

TEST_MODE = False

ridership = pd.read_parquet("ridership.parquet")
ridership = ridership.drop(columns=["index"])
ridership = ridership.sort_values(["transit_timestamp", "station_complex_id"])
stations = pd.read_parquet("stations.parquet")
ridership["year"] = ridership["transit_timestamp"].dt.year
ridership["month"] = ridership["transit_timestamp"].dt.month
ridership["hour"] = ridership["transit_timestamp"].dt.hour
ridership["weekday"] = ridership["transit_timestamp"].dt.dayofweek
ridership = ridership.merge(
    stations[["station_complex_id", "borough"]],
    on="station_complex_id",
    how="left"
)
ridership = ridership.dropna()

weather = pd.read_parquet("weather.parquet")
ridership = ridership.merge(
    weather,
    on=["borough", "transit_timestamp"],
    how="left",
    validate="many_to_one"
)

calendar = pd.read_parquet("calendar.parquet")

ridership["date"] = ridership["transit_timestamp"].dt.normalize()

ridership = ridership.merge(
    calendar,
    on="date",
    how="left",
    validate="many_to_one"
)

ridership = ridership.dropna()
ridership = ridership.drop(columns=["date"])
ridership.head()

if TEST_MODE:
    ridership = ridership.sample(
        n=100000,
        random_state=42
    ).sort_values(["transit_timestamp", "station_complex_id"])

ridership_train = ridership[ridership["transit_timestamp"] < "2025-07-01"].drop(columns="transit_timestamp")
ridership_val = ridership[(ridership["transit_timestamp"] >= "2025-07-01") &(ridership["transit_timestamp"] < "2026-07-01")].drop(columns="transit_timestamp")
ridership_test = ridership[ridership["transit_timestamp"] >= "2026-07-01"].drop(columns="transit_timestamp")

X_train = ridership_train.drop(columns=["ridership"])
X_val = ridership_val.drop(columns=["ridership"])
X_test = ridership_test.drop(columns=["ridership"])

y_train = ridership_train["ridership"]
y_val = ridership_val["ridership"]
y_test = ridership_test["ridership"]

###PREPROCESSING###
numerical_cols = ["year", "temperature_2m", "precipitation", "snowfall", "relative_humidity_2m", "wind_speed_10m"]
categorical_cols = ["station_complex_id", "borough", "month", "hour", "weekday"]
binary_cols = ["public_holiday"]
preprocessor = ColumnTransformer([
    ("numerical", StandardScaler(), numerical_cols),
    ("categorical", OneHotEncoder(handle_unknown="ignore",dtype=np.float32), categorical_cols),
    ("binary", "passthrough", ["public_holiday"])
], sparse_threshold=1.0)

###PIPELINE###
pipeline = Pipeline([
    ("preprocessor", preprocessor),
    ("model", ElasticNet())
])

###HYPERPARAMETER GRID###
param_grid = {
    "model__alpha": np.logspace(-2, 2, 5),
    "model__l1_ratio": np.linspace(0.1, 1, 5)
}

import os
from sklearn.base import clone
from sklearn.model_selection import ParameterGrid

progress_path = "elastic_net_progress_test.joblib" if TEST_MODE else "elastic_net_progress.joblib"
model_path = "elastic_net_model_test.joblib" if TEST_MODE else "elastic_net_model.joblib"

# Resume completed parameter combinations from Google Drive.
results = joblib.load(progress_path) if os.path.exists(progress_path) else []
completed = [r["params"] for r in results]
grid = list(ParameterGrid(param_grid))

from joblib import Parallel, delayed

def evaluate(params):
    model = clone(pipeline)
    model.set_params(**params)

    model.fit(X_train, y_train)
    lasso_pred = model.predict(X_val)
    score = -mean_squared_error(y_val, lasso_pred)

    return {"params": params, "score": score}

remaining = [p for p in grid if p not in completed]

for result in Parallel(
    n_jobs=2,
    prefer="threads",
    return_as="generator_unordered",
    pre_dispatch=2,
    batch_size=1
)(delayed(evaluate)(p) for p in remaining):

    results.append(result)
    joblib.dump(results, progress_path + ".tmp")
    os.replace(progress_path + ".tmp", progress_path)
    print(f"Completed {len(results)}/{len(grid)}", flush=True)

# Refit the best combination on the full training and validation sets.
X_full = pd.concat([X_train, X_val])
y_full = pd.concat([y_train, y_val])
best = max(results, key=lambda r: r["score"])
best_model = clone(pipeline)
best_model.set_params(**best["params"])
best_model.fit(X_full, y_full)
joblib.dump(best_model, model_path + ".tmp")
os.replace(model_path + ".tmp", model_path)
print("Model successfully saved.")

y_pred = best_model.predict(X_test)
print("Test MSE:", mean_squared_error(y_test, y_pred))
print("Test RMSE:", np.sqrt(mean_squared_error(y_test, y_pred)))
print("Optimal alpha:", best["params"]["model__alpha"])
print("Optimal L1 ratio:", best["params"]["model__l1_ratio"])

ridership["ridership"].describe()

from sklearn.linear_model import LinearRegression
baseline_model = Pipeline([
    ("preprocessor", clone(preprocessor)),
    ("model", LinearRegression())
])
baseline_model.fit(X_full, y_full)
baseline_pred = baseline_model.predict(X_test)
baseline_rmse = np.sqrt(mean_squared_error(y_test, baseline_pred))
lasso_rmse = np.sqrt(mean_squared_error(y_test, y_pred))

print("OLS RMSE:", baseline_rmse)
print("Elastic Net RMSE:", lasso_rmse)
print("RMSE reduction (%):", 100 * (1 - lasso_rmse / baseline_rmse))

from sklearn.metrics import mean_absolute_error, r2_score

### BASELINE RESULTS ###
with open("baseline_results.txt", "w") as f:
    f.write("MULTIPLE LINEAR REGRESSION (OLS)\n")
    f.write("--------------------------------\n")
    f.write(f"Test MSE: {mean_squared_error(y_test, baseline_pred):.4f}\n")
    f.write(f"Test RMSE: {baseline_rmse:.4f}\n")
    f.write(f"Test MAE: {mean_absolute_error(y_test, baseline_pred):.4f}\n")
    f.write(f"Test R²: {r2_score(y_test, baseline_pred):.4f}\n")

### ELASTIC NET RESULTS ###
with open("elastic_net_results.txt", "w") as f:
    f.write("ELASTIC NET REGRESSION\n")
    f.write("--------------------------------\n")
    f.write(f"Optimal alpha: {best['params']['model__alpha']}\n")
    f.write(f"Optimal L1 ratio: {best['params']['model__l1_ratio']}\n")
    f.write(f"Validation RMSE: {np.sqrt(-best['score']):.4f}\n")
    f.write(f"Test MSE: {mean_squared_error(y_test, y_pred):.4f}\n")
    f.write(f"Test RMSE: {lasso_rmse:.4f}\n")
    f.write(f"Test MAE: {mean_absolute_error(y_test, y_pred):.4f}\n")
    f.write(f"Test R²: {r2_score(y_test, y_pred):.4f}\n")
    f.write(f"RMSE reduction (%): {100 * (1 - lasso_rmse / baseline_rmse):.4f}\n")

print("Results successfully saved.")

"""#XGBoost"""

import os
import joblib
import xgboost as xgb
from sklearn.base import clone

###CONFIGURATION###
device = "cuda"  # Change to "cpu" if not using GPU

checkpoint_dir = ("xgboost_checkpoints_test" if TEST_MODE else "xgboost_checkpoints")
os.makedirs(checkpoint_dir, exist_ok=True)

progress_path = f"{checkpoint_dir}/progress.joblib"

###HYPERPARAMETER GRID###
###HYPERPARAMETER SEARCH###
from scipy.stats import loguniform
from sklearn.model_selection import ParameterSampler

param_dist = {
    "max_depth": [4, 6, 8, 10, 12],
    "learning_rate": loguniform(0.01, 1.0)
}

MAX_ROUNDS = 5000
PATIENCE = 50

grid = list(ParameterSampler(
    param_dist,
    n_iter=25,
    random_state=42
))

###VALIDATION SPLIT###
cv_preprocessor = clone(preprocessor)

dtrain = xgb.DMatrix(
    cv_preprocessor.fit_transform(X_train),
    label=y_train
)

dval = xgb.DMatrix(
    cv_preprocessor.transform(X_val),
    label=y_val
)

###CHECKPOINTING###
class CheckpointCallback(xgb.callback.TrainingCallback):
    def __init__(self, path):
        self.path = path

    def after_iteration(self, model, epoch, evals_log):
        rounds = model.num_boosted_rounds()
        stop = False

        if "validation" in evals_log:
            rmse = evals_log["validation"]["rmse"][-1]

            best_score = float(
                model.attr("best_score") or "inf"
            )

            if rmse < best_score:
                model.set_attr(
                    best_score=str(rmse),
                    best_iteration=str(rounds - 1)
                )

            best_iteration = int(model.attr("best_iteration"))

            stop = rounds - 1 - best_iteration >= PATIENCE

            if stop:
                model.set_attr(early_stopped="true")
                print(f"Early stopping at round {rounds}")

        if rounds % 25 == 0 or stop:
            model.save_model(self.path + ".tmp.ubj")
            os.replace(self.path + ".tmp.ubj", self.path)

        if rounds % 25 == 0:
          print(f"Completed {rounds} boosting rounds", flush=True)

        return stop


def train_model(params, data, path, evals=()):
    params = params.copy()
    total_rounds = params.pop("n_estimators", MAX_ROUNDS)

    model = None
    completed_rounds = 0

    if os.path.exists(path):
        model = xgb.Booster()
        model.load_model(path)
        completed_rounds = model.num_boosted_rounds()

    if completed_rounds < total_rounds and (
    model is None or model.attr("early_stopped") != "true"
):
        print(f"Resuming from {completed_rounds}/{total_rounds} rounds")

        model = xgb.train(
            {
                **params,
                "objective": "reg:squarederror",
                "eval_metric": "rmse",
                "tree_method": "hist",
                "device": device,
                "seed": 42
            },
            data,
            num_boost_round=total_rounds - completed_rounds,
            xgb_model=model,
            evals=list(evals),
            callbacks=[CheckpointCallback(path)],
            verbose_eval=25
        )

        model.save_model(path + ".tmp.ubj")
        os.replace(path + ".tmp.ubj", path)

    return model


###HYPERPARAMETER TUNING###
results = joblib.load(progress_path) if os.path.exists(progress_path) else []
completed = [r["params"] for r in results]

for i, params in enumerate(grid):

    if params in completed:
        continue

    print(f"Training combination {i+1}/{len(grid)}: {params}")

    model = train_model(
        params,
        dtrain,
        f"{checkpoint_dir}/combination_{i}.ubj",
        evals=[(dval, "validation")]
    )

    best_rounds = int(model.attr("best_iteration")) + 1

    val_pred = model.predict(
        dval,
        iteration_range=(0, best_rounds)
    )

    mse = mean_squared_error(dval.get_label(), val_pred)

    results.append({
        "params": params,
        "score": -mse,
        "best_rounds": best_rounds
    })

    joblib.dump(results, progress_path + ".tmp")
    os.replace(progress_path + ".tmp", progress_path)

    print(f"Completed {len(results)}/{len(grid)}")
    print(f"Validation RMSE: {np.sqrt(mse)}")

###REFIT BEST MODEL###
best = max(results, key=lambda r: r["score"])

del dtrain, dval

final_preprocessor = clone(preprocessor)

dfull = xgb.DMatrix(
    final_preprocessor.fit_transform(X_full),
    label=y_full
)

joblib.dump(
    final_preprocessor,
    f"{checkpoint_dir}/preprocessor.joblib"
)

best_model = train_model(
    {
        **best["params"],
        "n_estimators": best["best_rounds"]
    },
    dfull,
    f"{checkpoint_dir}/best_model.ubj"
)

del dfull

print("Model successfully saved.")

###MODEL EVALUATION###
dtest = xgb.DMatrix(final_preprocessor.transform(X_test))

xgb_pred = best_model.predict(dtest)

xgb_mse = mean_squared_error(y_test, xgb_pred)
xgb_rmse = np.sqrt(xgb_mse)

print("Test MSE:", xgb_mse)
print("Test RMSE:", xgb_rmse)
print("Optimal parameters:", best["params"])
print("Optimal boosting rounds:", best["best_rounds"])

print("Baseline RMSE:", baseline_rmse)
print("RMSE reduction (%):",
      100 * (1 - xgb_rmse / baseline_rmse))

with open("xgboost_results.txt", "w") as f:
    f.write("XGBOOST REGRESSION\n")
    f.write("--------------------------------\n")
    f.write(f"Optimal max depth: {best['params']['max_depth']}\n")
    f.write(f"Optimal learning rate: {best['params']['learning_rate']}\n")
    f.write(f"Optimal boosting rounds: {best['best_rounds']}\n")
    f.write(f"Validation RMSE: {np.sqrt(-best['score']):.4f}\n")
    f.write(f"Test MSE: {xgb_mse:.4f}\n")
    f.write(f"Test RMSE: {xgb_rmse:.4f}\n")
    f.write(f"Test MAE: {mean_absolute_error(y_test, xgb_pred):.4f}\n")
    f.write(f"Test R²: {r2_score(y_test, xgb_pred):.4f}\n")
    f.write(f"RMSE reduction (%): {100 * (1 - xgb_rmse / baseline_rmse):.4f}\n")

"""#Neural Net"""

import os
import joblib
import numpy as np
import pandas as pd
import torch
import torch.nn as nn
import pytorch_lightning as pl

from itertools import product
from scipy.sparse import issparse
from sklearn.base import clone
from sklearn.metrics import mean_squared_error, mean_absolute_error, r2_score
from torch.utils.data import Dataset, DataLoader
from pytorch_lightning.callbacks import EarlyStopping, ModelCheckpoint

### CONFIGURATION ###
pl.seed_everything(42, workers=True)

BATCH_SIZE = 256
MAX_EPOCHS = 100
PATIENCE = 10
NUM_WORKERS = 4

checkpoint_dir = (
    "mlp_checkpoints_test" if TEST_MODE else "mlp_checkpoints"
)

os.makedirs(checkpoint_dir, exist_ok=True)

progress_path = f"{checkpoint_dir}/progress.joblib"

### PREPROCESSING ###
nn_preprocessor = clone(preprocessor)

X_train_nn = nn_preprocessor.fit_transform(X_train).astype(np.float32)
X_val_nn = nn_preprocessor.transform(X_val).astype(np.float32)

### CUSTOM DATASET ###
class MTADataset(Dataset):

    def __init__(self, X, y):
        self.X = X
        self.y = torch.tensor(
            np.asarray(y),
            dtype=torch.float32
        )

    def __len__(self):
        return len(self.y)

    def __getitem__(self, index):
        x = self.X[index]

        if issparse(x):
            x = x.toarray()

        x = torch.as_tensor(x, dtype=torch.float32).flatten()

        return x, self.y[index]


### DATALOADER FUNCTION ###
def make_loader(X, y, training=False):

    return DataLoader(
        MTADataset(X, y),
        batch_size=BATCH_SIZE,
        shuffle=training,
        drop_last=training and len(y) % BATCH_SIZE == 1,
        num_workers=NUM_WORKERS,
        pin_memory=True,
        persistent_workers=NUM_WORKERS > 0
    )


### TRAINING AND VALIDATION LOADERS ###
train_loader = make_loader(X_train_nn, y_train, training=True)
val_loader = make_loader(X_val_nn, y_val)

print("Training observations:", len(train_loader.dataset))
print("Validation observations:", len(val_loader.dataset))
print("Input dimensions:", X_train_nn.shape[1])

class MLP_Maker(pl.LightningModule):

    def __init__(self, input_dim, hidden_dims=(128, 64, 32),
                 lr=0.001, dropout=0.1):

        super().__init__()
        self.save_hyperparameters()
        self.loss_fn = nn.MSELoss()

        layers = []

        ### HIDDEN LAYERS ###
        for hidden_dim in hidden_dims:

            layer = nn.Linear(input_dim, hidden_dim)

            # He initialization
            nn.init.kaiming_normal_(
                layer.weight,
                nonlinearity="relu"
            )
            nn.init.zeros_(layer.bias)

            layers.append(layer)
            layers.append(nn.BatchNorm1d(hidden_dim))
            layers.append(nn.ReLU())
            layers.append(nn.Dropout(dropout))

            input_dim = hidden_dim

        ### OUTPUT LAYER ###
        layers.append(nn.Linear(input_dim, 1))
        layers.append(nn.Softplus())

        self.network = nn.Sequential(*layers)

    def forward(self, x):
        return self.network(x).squeeze(-1)

    def training_step(self, batch, batch_idx):
        x, y = batch
        pred = self(x)
        loss = self.loss_fn(pred, y)

        self.log(
            "train_loss",
            loss,
            on_step=False,
            on_epoch=True
        )

        return loss

    def validation_step(self, batch, batch_idx):
        x, y = batch
        pred = self(x)
        loss = self.loss_fn(pred, y)

        self.log(
            "val_loss",
            loss,
            on_step=False,
            on_epoch=True
        )

        return loss

    def test_step(self, batch, batch_idx):
        x, y = batch
        pred = self(x)
        loss = self.loss_fn(pred, y)

        self.log(
            "test_loss",
            loss,
            on_step=False,
            on_epoch=True
        )

        return loss

    def configure_optimizers(self):
        return torch.optim.AdamW(
            self.parameters(),
            lr=self.hparams.lr,
            weight_decay=0.0001
        )

### HYPERPARAMETER GRID ###
learning_rates = [0.0001, 0.001, 0.003]
dropouts = [0.0, 0.1, 0.2]
architectures = [
    (64, 32),
    (128, 64, 32),
    (256, 128, 64)
]

grid = list(product(
    learning_rates,
    dropouts,
    architectures
))

### RESUME COMPLETED COMBINATIONS ###
results = joblib.load(progress_path) if os.path.exists(progress_path) else []

completed = [
    (r["lr"], r["dropout"], r["hidden_dims"])
    for r in results
]

### HYPERPARAMETER TUNING ###
for i, (lr, dropout, hidden_dims) in enumerate(grid):

    if (lr, dropout, hidden_dims) in completed:
        continue

    print(f"Training combination {i+1}/{len(grid)}")
    print(f"LR: {lr}, Dropout: {dropout}, Architecture: {hidden_dims}")

    pl.seed_everything(42, workers=True)

    model = MLP_Maker(
        input_dim=X_train_nn.shape[1],
        hidden_dims=hidden_dims,
        lr=lr,
        dropout=dropout
    )

    ### EARLY STOPPING ###
    early_stopping = EarlyStopping(
        monitor="val_loss",
        patience=PATIENCE,
        mode="min"
    )

    ### CHECKPOINTING ###
    combination_dir = f"{checkpoint_dir}/combination_{i}"

    checkpoint = ModelCheckpoint(
        dirpath=combination_dir,
        filename="best",
        monitor="val_loss",
        save_top_k=1,
        save_last=True,
        mode="min"
    )

    last_checkpoint = f"{combination_dir}/last.ckpt"

    resume_path = (
        last_checkpoint if os.path.exists(last_checkpoint)
        else None
    )

    ### TRAINING ###
    trainer = pl.Trainer(
        accelerator="gpu",
        devices=1,
        max_epochs=MAX_EPOCHS,
        callbacks=[early_stopping, checkpoint],
        enable_progress_bar=False,
        enable_model_summary=False,
        logger=False
    )

    trainer.fit(
        model,
        train_loader,
        val_loader,
        ckpt_path=resume_path
    )

    ### IDENTIFY OPTIMAL EPOCH COUNT ###
    best_epoch = torch.load(
        checkpoint.best_model_path,
        map_location="cpu",
        weights_only=False
    )["epoch"] + 1

    ### SAVE RESULTS ###
    results.append({
        "lr": lr,
        "dropout": dropout,
        "hidden_dims": hidden_dims,
        "best_epochs": best_epoch,
        "val_rmse": checkpoint.best_model_score.item() ** 0.5,
        "checkpoint": checkpoint.best_model_path
    })

    joblib.dump(results, progress_path + ".tmp")
    os.replace(progress_path + ".tmp", progress_path)

    print(f"Completed {len(results)}/{len(grid)}", flush=True)
    print(f"Best validation RMSE: {results[-1]['val_rmse']:.4f}")
    print(f"Optimal epochs: {best_epoch}")

    del model, trainer, checkpoint, early_stopping
    torch.cuda.empty_cache()


### SELECT BEST MODEL ###
best = min(results, key=lambda r: r["val_rmse"])

print("Optimal hyperparameters:", best)

### RELEASE TRAINING AND VALIDATION MEMORY ###
del train_loader, val_loader
del X_train_nn, X_val_nn

torch.cuda.empty_cache()

### COMBINE TRAINING AND VALIDATION DATA ###
X_full = pd.concat([X_train, X_val])
y_full = pd.concat([y_train, y_val])

### FINAL PREPROCESSING ###
final_nn_preprocessor = clone(preprocessor)

X_full_nn = final_nn_preprocessor.fit_transform(X_full).astype(np.float32)
X_test_nn = final_nn_preprocessor.transform(X_test).astype(np.float32)

joblib.dump(
    final_nn_preprocessor,
    f"{checkpoint_dir}/preprocessor.joblib"
)

### FINAL DATALOADERS ###
full_loader = make_loader(X_full_nn, y_full, training=True)
test_loader = make_loader(X_test_nn, y_test)

### INITIALIZE FRESH MODEL ###
pl.seed_everything(42, workers=True)

best_model = MLP_Maker(
    input_dim=X_full_nn.shape[1],
    hidden_dims=best["hidden_dims"],
    lr=best["lr"],
    dropout=best["dropout"]
)

### FINAL MODEL CHECKPOINTING ###
final_checkpoint = ModelCheckpoint(
    dirpath=f"{checkpoint_dir}/final",
    save_top_k=0,
    save_last=True,
    every_n_epochs=1
)

last_checkpoint = f"{checkpoint_dir}/final/last.ckpt"

resume_path = (
    last_checkpoint if os.path.exists(last_checkpoint)
    else None
)

### REFIT BEST MODEL ###
trainer = pl.Trainer(
    accelerator="gpu",
    devices=1,
    max_epochs=best["best_epochs"],
    callbacks=[final_checkpoint],
    enable_progress_bar=False,
    logger=False
)

trainer.fit(
    best_model,
    full_loader,
    ckpt_path=resume_path
)

trainer.save_checkpoint(
    f"{checkpoint_dir}/best_model.ckpt"
)

print("Model successfully saved.")

### MODEL EVALUATION ###
best_model.to("cuda")
best_model.eval()

predictions = []
actuals = []

with torch.no_grad():

    for x, y in test_loader:

        x = x.to(best_model.device, non_blocking=True)
        pred = best_model(x)

        predictions.append(pred.cpu().numpy())
        actuals.append(y.numpy())

mlp_pred = np.concatenate(predictions).reshape(-1)
mlp_actual = np.concatenate(actuals).reshape(-1)

### PERFORMANCE METRICS ###
mlp_mse = mean_squared_error(mlp_actual, mlp_pred)
mlp_rmse = np.sqrt(mlp_mse)
mlp_mae = mean_absolute_error(mlp_actual, mlp_pred)
mlp_r2 = r2_score(mlp_actual, mlp_pred)

rmse_reduction = 100 * (1 - mlp_rmse / baseline_rmse)

print("Test MSE:", mlp_mse)
print("Test RMSE:", mlp_rmse)
print("Test MAE:", mlp_mae)
print("Test R²:", mlp_r2)
print("Baseline RMSE:", baseline_rmse)
print("RMSE reduction (%):", rmse_reduction)

### RESULTS EXPORT ###
results_path = (
    "mlp_results_test.txt" if TEST_MODE
    else "mlp_results.txt"
)

with open(results_path, "w") as f:
    f.write("MULTILAYER PERCEPTRON\n")
    f.write("--------------------------------\n")
    f.write(f"Optimal learning rate: {best['lr']}\n")
    f.write(f"Optimal dropout: {best['dropout']}\n")
    f.write(f"Optimal architecture: {best['hidden_dims']}\n")
    f.write(f"Optimal epochs: {best['best_epochs']}\n")
    f.write(f"Validation RMSE: {best['val_rmse']:.4f}\n")
    f.write(f"Test MSE: {mlp_mse:.4f}\n")
    f.write(f"Test RMSE: {mlp_rmse:.4f}\n")
    f.write(f"Test MAE: {mlp_mae:.4f}\n")
    f.write(f"Test R²: {mlp_r2:.4f}\n")
    f.write(f"RMSE reduction (%): {rmse_reduction:.4f}\n")

print("Results successfully saved.")

"""#Visualizations"""

### ============================================================
### MODEL VISUALIZATIONS
### ============================================================

import os
import shap
import joblib
import torch
import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
import xgboost as xgb
import pytorch_lightning as pl

from pathlib import Path
from scipy.sparse import issparse
from sklearn.base import clone
from sklearn.metrics import mean_squared_error
from pytorch_lightning.callbacks import Callback, EarlyStopping


### ============================================================
### CONFIGURATION
### ============================================================

plot_dir = Path(
    "visualizations_test" if TEST_MODE else "visualizations"
)

plot_dir.mkdir(parents=True, exist_ok=True)

rng = np.random.default_rng(42)

plt.style.use("seaborn-v0_8-whitegrid")

plt.rcParams.update({
    "figure.figsize": (10, 6),
    "figure.dpi": 120,
    "font.size": 11,
    "axes.titlesize": 16,
    "axes.titleweight": "bold",
    "axes.labelsize": 12,
    "axes.spines.top": False,
    "axes.spines.right": False,
    "axes.grid": True,
    "grid.alpha": 0.25,
    "legend.frameon": False
})

OLS_COLOR = "#94A3B8"
ELASTIC_COLOR = "#6366F1"
XGB_COLOR = "#0F766E"
MLP_COLOR = "#2563EB"

TRAIN_COLOR = "#2563EB"
VAL_COLOR = "#E76F51"


def save_plot(filename):

    plt.tight_layout()

    plt.savefig(
        plot_dir / filename,
        dpi=300,
        bbox_inches="tight",
        facecolor="white"
    )

    plt.show()
    plt.close()

    print(f"Saved {filename}", flush=True)


### ============================================================
### LOAD TRAINED MODELS AND CHECKPOINTS
### ============================================================

xgb_dir = Path(
    "xgboost_checkpoints_test" if TEST_MODE
    else "xgboost_checkpoints"
)

mlp_dir = Path(
    "mlp_checkpoints_test" if TEST_MODE
    else "mlp_checkpoints"
)

elastic_model = joblib.load(
    "elastic_net_model_test.joblib" if TEST_MODE
    else "elastic_net_model.joblib"
)

xgb_model = xgb.Booster()

xgb_model.load_model(
    str(xgb_dir / "best_model.ubj")
)

xgb_preprocessor = joblib.load(
    xgb_dir / "preprocessor.joblib"
)

mlp_model = MLP_Maker.load_from_checkpoint(
    str(mlp_dir / "best_model.ckpt"),
    map_location="cpu"
)

mlp_model.eval()

mlp_preprocessor = joblib.load(
    mlp_dir / "preprocessor.joblib"
)

xgb_results = joblib.load(
    xgb_dir / "progress.joblib"
)

mlp_results = joblib.load(
    mlp_dir / "progress.joblib"
)

best_xgb = max(
    xgb_results,
    key=lambda r: r["score"]
)

best_mlp = min(
    mlp_results,
    key=lambda r: r["val_rmse"]
)


### ============================================================
### 1. MODEL PERFORMANCE COMPARISON
### ============================================================

print("Generating model performance comparison...")

model_names = [
    "OLS",
    "Elastic Net",
    "XGBoost",
    "MLP"
]

rmse_values = [
    baseline_rmse,
    lasso_rmse,
    xgb_rmse,
    mlp_rmse
]

model_colors = [
    OLS_COLOR,
    ELASTIC_COLOR,
    XGB_COLOR,
    MLP_COLOR
]

fig, ax = plt.subplots(figsize=(10, 6))

bars = ax.bar(
    model_names,
    rmse_values,
    color=model_colors,
    width=0.60
)

ax.bar_label(
    bars,
    fmt="%.2f",
    padding=6,
    fontsize=12,
    fontweight="bold"
)

ax.set_title(
    "Out-of-Sample Model Performance",
    pad=18
)

ax.set_ylabel("Test RMSE (Riders per Station-Hour)")

ax.set_ylim(
    0,
    max(rmse_values) * 1.18
)

ax.grid(axis="x", visible=False)

save_plot("01_model_comparison.png")


### ============================================================
### 2. XGBOOST CONVERGENCE
### ============================================================

print("Generating XGBoost convergence plot...")

from scipy.stats import loguniform
from sklearn.model_selection import ParameterSampler

# Reconstruct the original hyperparameter search order
xgb_grid = list(ParameterSampler(
    {
        "max_depth": [4, 6, 8, 10, 12],
        "learning_rate": loguniform(0.01, 1.0)
    },
    n_iter=25,
    random_state=42
))

best_index = next(
    i for i, params in enumerate(xgb_grid)
    if params == best_xgb["params"]
)

# Load winning model from the validation stage
xgb_cv_model = xgb.Booster()

xgb_cv_model.load_model(
    str(xgb_dir / f"combination_{best_index}.ubj")
)

# Reconstruct training-stage preprocessing
cv_prep = clone(preprocessor)

cv_prep.fit(X_train)

# Fixed samples for convergence visualization
train_idx = rng.choice(
    len(X_train),
    size=min(50000, len(X_train)),
    replace=False
)

val_idx = rng.choice(
    len(X_val),
    size=min(50000, len(X_val)),
    replace=False
)

dtrain_plot = xgb.DMatrix(
    cv_prep.transform(X_train.iloc[train_idx])
)

dval_plot = xgb.DMatrix(
    cv_prep.transform(X_val.iloc[val_idx])
)

n_rounds = xgb_cv_model.num_boosted_rounds()

rounds = np.unique(
    np.append(
        np.linspace(
            1,
            n_rounds,
            100,
            dtype=int
        ),
        best_xgb["best_rounds"]
    )
)

train_errors = []
val_errors = []

for r in rounds:

    train_pred = xgb_cv_model.predict(
        dtrain_plot,
        iteration_range=(0, int(r))
    )

    val_pred = xgb_cv_model.predict(
        dval_plot,
        iteration_range=(0, int(r))
    )

    train_errors.append(
        np.sqrt(
            mean_squared_error(
                y_train.iloc[train_idx],
                train_pred
            )
        )
    )

    val_errors.append(
        np.sqrt(
            mean_squared_error(
                y_val.iloc[val_idx],
                val_pred
            )
        )
    )

fig, ax = plt.subplots(figsize=(10, 6))

ax.plot(
    rounds,
    train_errors,
    label="Training",
    color=TRAIN_COLOR,
    linewidth=2.2
)

ax.plot(
    rounds,
    val_errors,
    label="Validation",
    color=VAL_COLOR,
    linewidth=2.2
)

ax.axvline(
    best_xgb["best_rounds"],
    linestyle="--",
    color="#475569",
    linewidth=1.5,
    label=f"Selected round ({best_xgb['best_rounds']})"
)

ax.set_title(
    "XGBoost Convergence",
    pad=18
)

ax.set_xlabel("Boosting Round")
ax.set_ylabel("Sampled RMSE (Riders per Station-Hour)")

ax.legend()

save_plot("02_xgboost_convergence.png")

del dtrain_plot, dval_plot, xgb_cv_model


### ============================================================
### 3. MLP CONVERGENCE
### ============================================================

print("Generating MLP convergence plot...")


class LossHistory(Callback):

    def __init__(self):

        super().__init__()

        self.train_rmse = []
        self.val_rmse = []

    def on_train_epoch_end(self, trainer, pl_module):

        metrics = trainer.callback_metrics

        if "train_loss" in metrics and "val_loss" in metrics:

            self.train_rmse.append(
                np.sqrt(metrics["train_loss"].item())
            )

            self.val_rmse.append(
                np.sqrt(metrics["val_loss"].item())
            )


pl.seed_everything(42, workers=True)

history_callback = LossHistory()

# Recreate original training and validation loaders
plot_train_loader = make_loader(
    cv_prep.transform(X_train).astype(np.float32),
    y_train,
    training=True
)

plot_val_loader = make_loader(
    cv_prep.transform(X_val).astype(np.float32),
    y_val
)

# Recreate winning architecture
plot_model = MLP_Maker(
    input_dim=plot_train_loader.dataset.X.shape[1],
    hidden_dims=best_mlp["hidden_dims"],
    lr=best_mlp["lr"],
    dropout=best_mlp["dropout"]
)

plot_early_stopping = EarlyStopping(
    monitor="val_loss",
    patience=PATIENCE,
    mode="min"
)

plot_trainer = pl.Trainer(
    accelerator="gpu" if torch.cuda.is_available() else "cpu",
    devices=1,
    max_epochs=MAX_EPOCHS,
    callbacks=[
        history_callback,
        plot_early_stopping
    ],
    enable_checkpointing=False,
    enable_progress_bar=False,
    enable_model_summary=False,
    logger=False
)

plot_trainer.fit(
    plot_model,
    plot_train_loader,
    plot_val_loader
)

epochs = np.arange(
    1,
    len(history_callback.train_rmse) + 1
)

optimal_epoch = int(
    np.argmin(history_callback.val_rmse)
) + 1

fig, ax = plt.subplots(figsize=(10, 6))

ax.plot(
    epochs,
    history_callback.train_rmse,
    label="Training",
    color=TRAIN_COLOR,
    linewidth=2.2
)

ax.plot(
    epochs,
    history_callback.val_rmse,
    label="Validation",
    color=VAL_COLOR,
    linewidth=2.2
)

ax.axvline(
    optimal_epoch,
    linestyle="--",
    color="#475569",
    linewidth=1.5,
    label=f"Best epoch ({optimal_epoch})"
)

ax.set_title(
    "MLP Convergence — Winning Configuration Rerun",
    pad=18
)

ax.set_xlabel("Epoch")
ax.set_ylabel("RMSE (Riders per Station-Hour)")

ax.legend()

save_plot("03_mlp_convergence.png")

del plot_model, plot_trainer
del plot_train_loader, plot_val_loader

torch.cuda.empty_cache()


### ============================================================
### SHAP SAMPLE PREPARATION
### ============================================================

print("Preparing SHAP observations...")

# Sample approximately 2,000 station-hours.
# Give every station approximately equal representation.

station_groups = X_test.groupby(
    "station_complex_id",
    observed=True
).indices

n_stations = len(station_groups)

samples_per_station = max(
    1,
    2000 // n_stations
)

sample_indices = []

for station, indices in station_groups.items():

    selected = rng.choice(
        indices,
        size=min(samples_per_station, len(indices)),
        replace=False
    )

    sample_indices.extend(selected)

sample_indices = np.asarray(sample_indices)

rng.shuffle(sample_indices)

X_sample = X_test.iloc[sample_indices]

# Background observations for SHAP
background_idx = rng.choice(
    len(X_full),
    size=min(200, len(X_full)),
    replace=False
)

X_background = X_full.iloc[background_idx]

print("SHAP observations:", len(X_sample))

print(
    "Stations represented:",
    X_sample["station_complex_id"].nunique()
)


### ============================================================
### SHAP HELPER FUNCTIONS
### ============================================================

def dense(X):

    if issparse(X):
        X = X.toarray()

    return np.asarray(X, dtype=np.float32)


# Human-readable feature names
feature_labels = {
    "station_complex_id": "Station Complex",
    "borough": "Borough",
    "year": "Year",
    "month": "Month",
    "hour": "Hour of Day",
    "weekday": "Day of Week",
    "temperature_2m": "Temperature",
    "precipitation": "Precipitation",
    "snowfall": "Snowfall",
    "relative_humidity_2m": "Relative Humidity",
    "wind_speed_10m": "Wind Speed",
    "public_holiday": "Public Holiday"
}


def aggregate_shap(shap_values, prep):

    encoded_names = prep.get_feature_names_out()

    grouped = {}

    for i, name in enumerate(encoded_names):

        # Remove ColumnTransformer prefix
        name = name.split("__", 1)[-1]

        # Combine one-hot-encoded features
        for col in categorical_cols:

            if name.startswith(col + "_"):
                name = col
                break

        if name not in grouped:

            grouped[name] = np.zeros(
                shap_values.shape[0],
                dtype=np.float64
            )

        # Sum signed contributions within each observation
        grouped[name] += shap_values[:, i]

    # Calculate mean absolute grouped SHAP values
    importance = {
        feature_labels.get(name, name):
        np.mean(np.abs(values))
        for name, values in grouped.items()
    }

    return pd.Series(importance).sort_values()


def plot_grouped_shap(
    shap_values,
    prep,
    title,
    filename,
    color
):

    importance = aggregate_shap(
        shap_values,
        prep
    )

    fig, ax = plt.subplots(figsize=(11, 7))

    bars = ax.barh(
        importance.index,
        importance.values,
        color=color,
        height=0.65
    )

    ax.bar_label(
        bars,
        fmt="%.2f",
        padding=5,
        fontsize=10
    )

    ax.set_xlim(
        0,
        max(importance.max() * 1.20, 1e-8)
    )

    ax.set_title(
        title,
        pad=18
    )

    ax.set_xlabel(
        "Mean Absolute Grouped SHAP Value (Riders per Station-Hour)"
    )

    ax.grid(axis="y", visible=False)

    save_plot(filename)


### ============================================================
### 4. XGBOOST SHAP
### ============================================================

print("Calculating XGBoost SHAP values...")

xgb_sample = xgb_preprocessor.transform(
    X_sample
)

# Native TreeSHAP
# Final column contains the bias term and is excluded
xgb_shap = xgb_model.predict(
    xgb.DMatrix(xgb_sample),
    pred_contribs=True
)[:, :-1]

plot_grouped_shap(
    shap_values=xgb_shap,
    prep=xgb_preprocessor,
    title="XGBoost Feature Importance",
    filename="04_xgboost_shap.png",
    color=XGB_COLOR
)

del xgb_sample, xgb_shap


### ============================================================
### 5. MLP SHAP
### ============================================================

print("Calculating MLP SHAP values...")

device = torch.device(
    "cuda" if torch.cuda.is_available() else "cpu"
)

mlp_model = mlp_model.to(device)
mlp_model.eval()

mlp_sample = dense(
    mlp_preprocessor.transform(X_sample)
)

mlp_background = dense(
    mlp_preprocessor.transform(X_background)
)

sample_tensor = torch.tensor(
    mlp_sample,
    dtype=torch.float32,
    device=device
)

background_tensor = torch.tensor(
    mlp_background,
    dtype=torch.float32,
    device=device
)

# Expected gradients approximation
mlp_explainer = shap.GradientExplainer(
    mlp_model.network,
    background_tensor
)

mlp_shap = mlp_explainer.shap_values(
    sample_tensor,
    nsamples=200,
    rseed=42
)

if isinstance(mlp_shap, list):
    mlp_shap = mlp_shap[0]

mlp_shap = np.asarray(mlp_shap).reshape(
    mlp_sample.shape
)

plot_grouped_shap(
    shap_values=mlp_shap,
    prep=mlp_preprocessor,
    title="MLP Feature Importance",
    filename="05_mlp_shap.png",
    color=MLP_COLOR
)

del mlp_explainer, mlp_shap
del sample_tensor, background_tensor

torch.cuda.empty_cache()


### ============================================================
### 6. ELASTIC NET SHAP
### ============================================================

print("Calculating Elastic Net SHAP values...")

elastic_preprocessor = elastic_model.named_steps[
    "preprocessor"
]

elastic_regression = elastic_model.named_steps[
    "model"
]

elastic_sample = dense(
    elastic_preprocessor.transform(X_sample)
)

elastic_background = dense(
    elastic_preprocessor.transform(X_background)
)

elastic_explainer = shap.LinearExplainer(
    elastic_regression,
    elastic_background
)

elastic_shap = elastic_explainer.shap_values(
    elastic_sample
)

plot_grouped_shap(
    shap_values=elastic_shap,
    prep=elastic_preprocessor,
    title="Elastic Net Feature Importance",
    filename="06_elastic_net_shap.png",
    color=ELASTIC_COLOR
)


### ============================================================
### COMPLETION
### ============================================================

print("All six visualizations successfully generated.")
print(f"Saved to: {plot_dir}")