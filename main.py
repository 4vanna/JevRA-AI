from fastapi import FastAPI

app = FastAPI(title="JevRA AI")


@app.get("/health")
def health():
    return {"status": "ok"}