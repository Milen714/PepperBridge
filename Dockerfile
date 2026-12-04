FROM python:2.7-slim

ENV APP_DIR=/opt/pepper-bridge \
    QI_SDK_PREFIX=/opt/naoqi-sdk \
    PYTHONPATH=/opt/naoqi-sdk/lib/python2.7/site-packages \
    LD_LIBRARY_PATH=/opt/naoqi-sdk/lib \
    BRIDGE_HOST=0.0.0.0 \
    BRIDGE_PORT=9999

WORKDIR ${APP_DIR}

# The archive is supplied with the build context. Extract it to a stable SDK path.
ARG NAOQI_SDK_ARCHIVE=pynaoqi-python2.7-2.8.7.4-linux64-20210819_141148.tar.gz
COPY ${NAOQI_SDK_ARCHIVE} /tmp/naoqi-sdk.tar.gz
COPY docker/extract_sdk.py /tmp/extract_sdk.py
# Keep the base image's Python runtime consistent; the SDK also bundles its
# own libpython2.7, which must not override that runtime through LD_LIBRARY_PATH.
RUN python2.7 /tmp/extract_sdk.py /tmp/naoqi-sdk.tar.gz "${QI_SDK_PREFIX}"

COPY app.py ${APP_DIR}/
COPY bridge/ ${APP_DIR}/bridge/
COPY clients/ ${APP_DIR}/clients/
COPY pepper/ ${APP_DIR}/pepper/
COPY assets/ ${APP_DIR}/assets/
COPY tests/ ${APP_DIR}/tests/
COPY docker/entrypoint.sh /usr/local/bin/pepper-bridge-entrypoint

EXPOSE 9999
ENTRYPOINT ["sh", "/usr/local/bin/pepper-bridge-entrypoint"]
