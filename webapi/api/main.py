from fastapi import FastAPI

app = FastAPI()

@app.get("/hello")
def get_hello() -> dict[str, str]:
    return {"message": "Hello World!"}