FROM node:22-alpine

WORKDIR /app

COPY frontend/package*.json ./
RUN npm install --registry=https://registry.npmmirror.com/

COPY frontend /app

CMD ["npm", "run", "dev", "--", "--host", "0.0.0.0"]
