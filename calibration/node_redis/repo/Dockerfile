FROM node:22-slim
WORKDIR /srv
COPY package.json .
RUN npm install --omit=dev
COPY server.js seed.js ./
CMD ["sh", "-c", "node seed.js && node server.js"]
