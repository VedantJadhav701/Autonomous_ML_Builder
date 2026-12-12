---
title: AutoStack Engine
emoji: 🚀
colorFrom: blue
colorTo: purple
sdk: docker
app_port: 8000
pinned: false
---

<div align="center">
  <img src="https://raw.githubusercontent.com/VedantJadhav701/Autonomous_ML_Builder/main/frontend/public/logo.png" width="100" height="100" alt="AutoStack Logo" />
  <h1>AutoStack AI — The Autonomous ML Lifecycle Platform</h1>
  <p><b>Production-grade ML workflow from Raw CSV to Low-Latency REST API in under 60 seconds.</b></p>

  [![Version](https://img.shields.io/badge/version-1.0.0-blue.svg)](https://github.com/VedantJadhav701/Autonomous_ML_Builder)
  [![License: MIT](https://img.shields.io/badge/License-MIT-black.svg)](https://opensource.org/licenses/MIT)
  [![Vercel](https://img.shields.io/badge/Deployment-Live-success.svg)](https://autostack-ai.vercel.app)
</div>

---

## ⚡ The Vision

AutoStack is not just another AutoML tool. It is a **Production-First ML Engine** designed for teams who need to scale intelligence without the operational mess. It automates the most brittle parts of the machine learning lifecycle—feature engineering, hyperparameter tuning, drift detection, and production-ready inference—within a sleek, glassmorphic dashboard.

### 🌐 [Live Platform Demo →](https://autostack-ai.vercel.app)

---

## 🚀 Key Capabilities

### 🧠 **Autonomous Pipeline Synthesis**
The engine profiles your data in real-time, handling missing values through probabilistic imputation and selecting optimal encoding strategies (Target vs. One-Hot) based on cardinality.

### ⚡ **Neural Ensemble Engine**
Runs parallel hyperparameter optimization on a curated stack of Gradient Boosted Trees and Stacking Regressors. Verified to deliver high-accuracy models in resource-constrained environments.

### 🔍 **Integrated Explainability (SHAP)**
Every prediction is accompanied by structural explanations. Understand *why* the model made a decision with built-in SHAP visualizations available directly in the production API.

### 📡 **Instant Production API**
One-click deployment to a low-latency REST endpoint. Engineered for high-frequency environments with sub-10ms inference and built-in statistical drift monitoring.

---

## 🛠 Tech Stack

- **Frontend**: Next.js 16 (Turbopack), Tailwind CSS, Framer Motion, Lottie-React.
- **Backend Core**: FastAPI (Python 3.9), Scikit-Learn, LightGBM, Pandas.
- **Database/Auth**: Supabase (PostgreSQL).
- **Inference Cloud**: Hugging Face Spaces (Dockerized Engine).
- **Observability**: Vercel Analytics, Recharts.

---

## 📐 Architecture

```mermaid
graph TD
    User([End User]) -->|Upload CSV| Dashboard[Next.js Studio]
    Dashboard -->|POST /train| Engine[Hugging Face Engine]
    Engine -->|Profile| Profiler[Data Profiler]
    Profiler -->|Search| Tuner[Optuna Hyper-Tuner]
    Tuner -->|Serialize| ModelStore[Joblib Pipeline]
    Engine -->|Return| Results[Dashboard Metrics]
    
    API[Live REST API] -->|POST /predict| ModelStore
    ModelStore -->|Return| Preds[Predictions + SHAP]
    Preds -->|Alert| Drift[Drift Monitor]
```

---

## 🚦 Getting Started

### 🐍 **Local Engine Setup**
```bash
git clone https://github.com/VedantJadhav701/Autonomous_ML_Builder.git
cd Autonomous_ML_Builder
pip install -r requirements.txt

# Local development: skip sign-in (every request is treated as one local user)
AUTH_MODE=disabled uvicorn app.main:app --host 0.0.0.0 --port 8000
```

In production the engine verifies Supabase sign-in tokens and keeps every customer's models separate.
Copy `.env.example` and set `SUPABASE_JWT_SECRET` (or `SUPABASE_URL`) and `ALLOWED_ORIGINS`. Without auth
configured the engine refuses requests instead of serving them openly.

**Durable storage.** By default everything lives under `DATA_DIR` on local disk, which is fine for development
but is wiped when a free-tier container is rebuilt. For production set `DATABASE_URL` (PostgreSQL, e.g. Supabase)
and `S3_BUCKET` + `S3_*` (any S3-compatible bucket). The registry then lives in Postgres, every trained model is
uploaded to the bucket, and a fresh server downloads what it needs on first use. `GET /health` reports
`storage.durable`, and the engine logs a warning at startup when it is not. Run one engine instance: the training
queue and the local model cache are per-process.

```bash
pip install -r requirements-dev.txt && pytest      # 100+ tests, including two-user isolation checks
```

**Data health and database import.** Before training, the studio flags target leakage and data-quality
problems and lets you leave columns out. On *Clean Data* you can also import a table from PostgreSQL: use a
read-only database user; the password is used for that one request and never stored. Only publicly reachable
databases are allowed unless `ALLOW_PRIVATE_DB_HOSTS=true`.

**Calling a model from your own app:** create an API key on the *Models* page (it can only run predictions on
that one model), then `POST /predict` with the header `X-API-Key: ask_...`. Models are versioned, and you can roll
back from the same page.

### ⚛️ **Frontend Dashboard Setup**
```bash
cd frontend
npm install
npm run dev
```

---

## 📈 Enterprise & Bespoke Solutions

For organizations requiring:
- **Unlimited Data Processing** (Millions of rows)
- **Deep Neural Network Architectures** (PyTorch/GPU)
- **Custom Database Connectors** (Snowflake, BigQuery)
- **Air-Gapped Private Cloud Deployment**

### 📅 [Book a Strategy Session →](https://calendly.com/vedantjadhav1414/30min)

---

## 📜 License & Author

Distributed under the **MIT License**. Built with 💎 and coffee by **Vedant Jadhav**.

- **LinkedIn**: [linkedin.com/in/vedantjadhav-ai](https://linkedin.com/in/vedantjadhav-ai)
- **Portfolio**: [autostack-ai.vercel.app](https://autostack-ai.vercel.app)
