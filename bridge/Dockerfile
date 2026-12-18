FROM node:20-alpine

WORKDIR /app

# Copy package files first for caching
COPY package*.json ./

RUN npm install

# Copy project
COPY . .

# Expose port
EXPOSE 8080

CMD ["node", "index.js"]
