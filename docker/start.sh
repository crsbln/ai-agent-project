#!/bin/sh
# Start the API in the background and Streamlit in the foreground.
# If either process exits, the container stops (and Docker can restart it).
set -e
uvicorn company_assistant.api:app --host 0.0.0.0 --port 8000 &
API_PID=$!
streamlit run app.py --server.address 0.0.0.0 --server.port 8501 --server.headless true &
UI_PID=$!
wait -n 2>/dev/null || wait $API_PID $UI_PID
kill $API_PID $UI_PID 2>/dev/null || true
