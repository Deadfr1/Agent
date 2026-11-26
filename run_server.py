import uvicorn
import sys
import os

# Устанавливаем текущую директорию
os.chdir(r"C:\Users\vitalu\Desktop\support agent")

# Запускаем uvicorn
uvicorn.run("app.main:app", host="0.0.0.0", port=8000)