FROM cgr.dev/chainguard/wolfi-base AS builder

ENV LANG=C.UTF-8
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV PATH="/wdms/venv/bin:$PATH"

WORKDIR /wdms
ARG version=3.15
RUN apk add python-${version} py${version}-pip python-${version}-dev build-base libffi-dev --no-cache

RUN python3 -m venv /wdms/venv

COPY requirements.txt .
RUN pip3 install --no-cache-dir -r requirements.txt --extra-index-url "https://community.opengroup.org/api/v4/projects/465/packages/pypi/simple" \
    && pip3 install --no-cache-dir --upgrade --force-reinstall "setuptools>=84.1.0" "msgpack>=1.2.1" \
    && python3 -m pip uninstall -y pip \
    && rm -rf /root/.cache/pip /wdms/venv/lib/python*/ensurepip /usr/lib/python*/ensurepip


FROM cgr.dev/chainguard/wolfi-base AS production

EXPOSE 8080
WORKDIR /wdms

ENV PYTHONUNBUFFERED=1
ENV PATH="/wdms/venv/bin:$PATH"

ARG build_date
ARG build_number
ARG build_origin="Personal build"
ARG commit_id
ARG commit_branch
ENV OS_WELLBORE_DDMS_BUILD_DETAILS=build_date=$build_date;build_number=$build_number;build_origin=$build_origin;commit_id=$commit_id;commit_branch=$commit_branch
# kept apart from the build details, a commit message may contain ";" or "="
ARG commit_message
ENV OS_WELLBORE_DDMS_COMMIT_MESSAGE="$commit_message"

ARG version=3.15
RUN apk add python-${version} --no-cache

COPY /app ./app
COPY --from=builder /wdms/venv ./venv

RUN chown -R nonroot:nonroot /wdms/app

USER nonroot

ENTRYPOINT ["uvicorn"]
CMD ["app.wdms_app:wdms_app", "--host", "0.0.0.0", "--port", "8080"]
