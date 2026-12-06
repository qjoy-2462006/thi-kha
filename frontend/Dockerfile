# syntax=docker/dockerfile:1
# Multi-stage build: tiny Node 22 Alpine image serving Next standalone (PRD §6).

FROM node:22-alpine AS deps
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci

FROM node:22-alpine AS build
WORKDIR /app
COPY --from=deps /app/node_modules ./node_modules
COPY . .
# Rewrites are baked into the build manifest, so the backend URL must be an
# ARG here; compose passes the Docker-network address.
ARG BACKEND_URL=http://backend:8000
ENV BACKEND_URL=$BACKEND_URL
# Browser-side origin for the SSE stream (inlined into the client bundle).
ARG NEXT_PUBLIC_SSE_BASE=http://localhost:8000
ENV NEXT_PUBLIC_SSE_BASE=$NEXT_PUBLIC_SSE_BASE
RUN npm run build

FROM node:22-alpine AS run
WORKDIR /app
ENV NODE_ENV=production
RUN addgroup -S app && adduser -S app -G app
COPY --from=build /app/.next/standalone ./
COPY --from=build /app/.next/static ./.next/static
COPY --from=build /app/public ./public
USER app
EXPOSE 3000
ENV PORT=3000 HOSTNAME=0.0.0.0
CMD ["node", "server.js"]
