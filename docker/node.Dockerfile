# The Node sandbox image: pca-sandbox:dev plus Node 24, npm and classic yarn, copied from the official
# image. Everything the verifier needs (Python 3.12 with pytest, git, the /etc/pca-sandbox marker, the
# runner user, the entrypoint) comes from the base unchanged.
#
# Node 24, measured: v24.23.0 and v26.14.0 were both LTS on 2026-11-30, and only node:24-trixie-slim
# bundles classic yarn (1.22.22); node:26-trixie-slim has node, npm and npx only. The node binary links
# only glibc, libstdc++ and libgcc_s, which the trixie base already has, so there is no apt step.
#
# Built and stamped by pca.lang.node_env.build_base(): tag pca-node:dev, label pca.stamp = a hash of the
# sandbox recipe stamp and this file.
FROM node:24-trixie-slim AS node

FROM pca-sandbox:dev
USER root
COPY --from=node /usr/local/bin/node /usr/local/bin/node
# npm and corepack. Corepack is not linked: everything it does is a download.
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
COPY --from=node /opt/yarn-v1.22.22 /opt/yarn-v1.22.22
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
 && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx \
 && ln -s /opt/yarn-v1.22.22/bin/yarn /usr/local/bin/yarn \
 && ln -s /opt/yarn-v1.22.22/bin/yarnpkg /usr/local/bin/yarnpkg \
 && node --version && npm --version && yarn --version
USER runner
