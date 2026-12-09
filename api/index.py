from fastapi import FastAPI

app = FastAPI(title="opencode")


@app.get("/")
def root():
    return {"status": "ok", "app": "opencode"}


@app.get("/health")
def health():
    return {"status": "ok"}
