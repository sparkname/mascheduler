FROM python:3.11-slim

# 预装测试集常用依赖，沙箱运行时断网执行，无需现场 pip install
RUN pip install --no-cache-dir -i https://pypi.tuna.tsinghua.edu.cn/simple \
    pytest \
    pytest-json-report \
    fastapi \
    httpx \
    pydantic \
    sqlalchemy \
    uvicorn \
    pycryptodome \
    cryptography

WORKDIR /work
CMD ["python", "-m", "pytest", "--version"]
