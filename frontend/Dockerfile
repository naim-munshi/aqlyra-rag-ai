FROM node:24-alpine AS deps

RUN apk upgrade --no-cache

WORKDIR /app

COPY package.json package-lock.json ./

RUN npm ci


FROM node:24-alpine AS builder

RUN apk upgrade --no-cache

WORKDIR /app

ARG NEXT_PUBLIC_GOOGLE_CLIENT_ID=""

ENV NEXT_TELEMETRY_DISABLED=1
ENV BACKEND_API_URL=http://backend:8000/api/v1
ENV NEXT_PUBLIC_GOOGLE_CLIENT_ID=$NEXT_PUBLIC_GOOGLE_CLIENT_ID

COPY --from=deps /app/node_modules ./node_modules
COPY . .

RUN mkdir -p public
RUN npm run build


FROM node:24-alpine AS runner

RUN apk upgrade --no-cache

WORKDIR /app

ENV NODE_ENV=production
ENV NEXT_TELEMETRY_DISABLED=1
ENV HOSTNAME=0.0.0.0
ENV PORT=3000
ENV BACKEND_API_URL=http://backend:8000/api/v1

# The standalone runtime starts node directly; package installers are build-only.
# Remove the unused bundled npm/yarn tools, not application node_modules.
RUN rm -rf /usr/local/lib/node_modules/npm /usr/local/bin/npm /usr/local/bin/npx \
    /opt/yarn* /usr/local/bin/yarn /usr/local/bin/yarnpkg \
    && test -x /usr/local/bin/node \
    && ! command -v npm && ! command -v npx

RUN addgroup --system --gid 1001 nodejs \
    && adduser --system --uid 1001 nextjs

COPY --from=builder --chown=nextjs:nodejs /app/public ./public
COPY --from=builder --chown=nextjs:nodejs /app/.next/standalone ./
COPY --from=builder --chown=nextjs:nodejs /app/.next/static ./.next/static

USER nextjs

EXPOSE 3000

CMD ["node", "server.js"]
