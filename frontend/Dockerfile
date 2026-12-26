FROM node:24-alpine AS build

WORKDIR /app

COPY package.json yarn.lock ./
RUN yarn install --frozen-lockfile

COPY . .
ARG REACT_APP_TILE_URL=""
ENV REACT_APP_TILE_URL=$REACT_APP_TILE_URL
ARG SOURCE_COMMIT="unknown"
RUN yarn build && echo "$SOURCE_COMMIT" > build/version.txt

FROM nginx:1.27-alpine

COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/build /usr/share/nginx/html

EXPOSE 80
