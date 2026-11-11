# Lambda container for the web app + API (arm64, Python 3.12).
# Built and pushed by the MechanicApp CDK stack (infra/stacks/app.py).
FROM public.ecr.aws/lambda/python:3.12-arm64

COPY pyproject.toml uv.lock ./
RUN pip install --no-cache-dir uv==0.11.16 \
 && uv export --frozen --no-dev --no-emit-project --no-hashes -o /tmp/req.txt \
 && pip install --no-cache-dir -r /tmp/req.txt --target "${LAMBDA_TASK_ROOT}" \
 && pip uninstall -y uv && rm /tmp/req.txt

COPY src/mechanic_rag ${LAMBDA_TASK_ROOT}/mechanic_rag

CMD ["mechanic_rag.app.handler.handler"]
