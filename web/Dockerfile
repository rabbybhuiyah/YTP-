FROM node:22-slim
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci
COPY . .
# The /api rewrite target is fixed at build time.
ARG API_URL=http://api:8000
ENV API_URL=$API_URL
RUN npm run build
CMD ["npm", "run", "start", "--", "-p", "3000"]
