# An agent and a program that are no Cognis: Python and the official A2A SDK, nothing else.
FROM python:3.12-slim
RUN pip install --no-cache-dir "a2a-sdk[http-server]==1.4.1" "uvicorn>=0.35,<1"
WORKDIR /outside
COPY agent.py program.py ./
