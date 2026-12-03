FROM maven:3.9-eclipse-temurin-21 AS build
WORKDIR /src
COPY pom.xml .
COPY src ./src
RUN mvn -B -q package dependency:copy-dependencies
FROM eclipse-temurin:21-jre
WORKDIR /app
COPY --from=build /src/target/classes /app/classes
COPY --from=build /src/target/dependency /app/lib
ENV DB_PATH=/data/auth.db
EXPOSE 8001
CMD ["java", "-cp", "/app/classes:/app/lib/*", "AuthServer"]
