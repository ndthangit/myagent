FROM node:22-alpine AS builder

WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci
COPY . .

ARG VITE_AGENT_API_URL=http://localhost:2026
ARG VITE_ASSISTANT_ID=agent
ENV VITE_AGENT_API_URL=$VITE_AGENT_API_URL \
    VITE_ASSISTANT_ID=$VITE_ASSISTANT_ID
RUN npm run build

FROM nginx:1.27-alpine
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=builder /app/dist /usr/share/nginx/html
EXPOSE 80
