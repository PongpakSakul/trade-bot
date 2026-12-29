FROM node:24-slim
WORKDIR /srv
COPY package*.json ./
RUN npm ci
COPY . .
ENV API_ORIGIN=http://api:8011
RUN npm run build
CMD ["npm","start"]
