FROM node:22-alpine AS frontend-builder

WORKDIR /app/frontend

COPY frontend/package*.json ./
RUN npm ci --registry=https://registry.npmmirror.com/

COPY frontend ./
ARG VITE_PUBLIC_BASE=/studyagent/
ENV VITE_PUBLIC_BASE=$VITE_PUBLIC_BASE
RUN npm run build

FROM nginx:1.27-alpine

COPY nginx/nginx.conf /etc/nginx/nginx.conf
COPY --from=frontend-builder /app/frontend/dist /usr/share/nginx/html
