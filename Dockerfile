# echo — 多阶段构建：前端产物 + 后端服务
# 注意：M3 部署里程碑会完善；此处为 M0 骨架。

# 阶段 1：构建前端 frontend_v2（R-164；vite 7 需要 Node ^20.19/>=22.12）
FROM node:22-alpine AS frontend-v2-build
WORKDIR /build/frontend_v2
COPY frontend_v2/package.json frontend_v2/package-lock.json* ./
RUN npm install
COPY frontend_v2/ ./
RUN npm run build

# 阶段 2：后端运行时
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 TZ=Asia/Shanghai
WORKDIR /app

COPY backend/requirements.txt backend/requirements.txt
RUN pip install --no-cache-dir -r backend/requirements.txt

COPY backend/ ./backend/
# R-208：老前端 frontend/ 已下线；只把 frontend_v2 产物进镜像（main.py 挂根路径 /）
COPY --from=frontend-v2-build /build/frontend_v2/dist ./frontend_v2/dist

# alembic/env.py 与历史 revision 使用 `from app.xxx` 绝对导入，且 alembic.ini 的
# prepend_sys_path 是相对 cwd 的 `.`；工作目录必须是 /app/backend，否则首次启动
# 迁移直接 ModuleNotFoundError: No module named 'app'（与本地 `cd backend` 启动一致）。
WORKDIR /app/backend

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
