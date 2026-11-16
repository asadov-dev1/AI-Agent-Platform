# PostgreSQL 16 (Alpine) with the pgvector extension.
#
# Built on the SAME base image the platform has always used
# (postgres:16-alpine, musl libc). Keeping the base unchanged matters:
# moving an existing data directory to a glibc-based image changes text
# collation order and silently invalidates btree indexes on text columns
# (for example the unique index on users.username).
#
# pgvector is compiled in a throwaway stage; only the built extension
# files are copied into the final image, so no compiler ships to
# production.
ARG PG_IMAGE=postgres:16-alpine
ARG PGVECTOR_VERSION=v0.8.0

FROM ${PG_IMAGE} AS build
ARG PGVECTOR_VERSION
RUN apk add --no-cache build-base git
# with_llvm=no: skip JIT bitcode (it would need clang/llvm at build time).
# OPTFLAGS="": no -march=native, so the image runs on any x86-64/arm64 host.
RUN git clone --depth 1 --branch ${PGVECTOR_VERSION} https://github.com/pgvector/pgvector.git /src \
    && cd /src \
    && make OPTFLAGS="" with_llvm=no \
    && make OPTFLAGS="" with_llvm=no DESTDIR=/out install

FROM ${PG_IMAGE}
COPY --from=build /out/usr/local/lib/postgresql/ /usr/local/lib/postgresql/
COPY --from=build /out/usr/local/share/postgresql/extension/ /usr/local/share/postgresql/extension/
