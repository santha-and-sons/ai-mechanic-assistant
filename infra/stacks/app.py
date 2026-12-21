"""The web app + API: one arm64 Lambda (container image) behind a Function URL.

Nothing runs between requests: no API Gateway, NAT, database or server. The Function URL streams
responses (chat answers appear as they are written) through the image's own runtime loop,
rag/src/mechanic_rag/app/runtime.py, as AWS's Python runtime cannot stream. The Lambda reads
the LanceDB index and LEMON pages straight from S3 and calls Bedrock (Cohere Embed for query
vectors, Claude for answers). The API sits behind a shared password stored as a
SecureString in Parameter Store (on by default; -c appPassword=off removes it). Create it once:

    aws ssm put-parameter --name /mechanic/app-password --type SecureString --value '<password>'

The phone app signs in with Apple instead (rag/src/mechanic_rag/auth.py). Its session key, once:

    aws ssm put-parameter --name /mechanic/session-secret --type SecureString --value "$(openssl rand -hex 32)"

and who may sign in: python -m mechanic_rag.auth allow <email>.

Context: stream (on/off, default on), catalogue (on/off, default on: pick LEMON vehicles to index), indexName (default starter_v3: the 10-vehicle Cohere index; tables keep their headers when split), chatModelId, embedModelId, appPassword (on/off),
rerank (on/off, default on: Cohere Rerank 3.5 re-orders search results; it runs in rerankRegion,
default ap-northeast-1, as Bedrock has no reranker in ap-southeast-2), uploads (on/off, default on).

Uploads (rag/src/mechanic_rag/uploads.py): the browser posts PDFs straight to
s3://<bucket>/uploads/ (the bucket's CORS rule is in data.py), the API queues a job on an SQS
FIFO queue with one message group, and a worker Lambda (same image) indexes jobs one at a
time, so the live index only ever has one writer. Scanned PDFs go through Amazon Textract, and
Claude names the vehicle from the PDF's opening pages (the page asks only for the file).
"""

from pathlib import Path

import aws_cdk as cdk
from aws_cdk import aws_ecr_assets as ecr_assets
from aws_cdk import aws_events as events
from aws_cdk import aws_events_targets as targets
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_lambda_event_sources as event_sources
from aws_cdk import aws_logs as logs
from aws_cdk import aws_sqs as sqs
from constructs import Construct

RAG_DIR = Path(__file__).resolve().parents[2] / "rag"
PASSWORD_PARAM = "/mechanic/app-password"
# Plate lookup keys, SecureStrings created by hand: PlateAPI (default) and CarRegistrationAPI (RegCheck).
PLATEAPI_PARAM = "/mechanic/plateapi-key"
SESSION_SECRET_PARAM = "/mechanic/session-secret"  # signs the phone app's sessions (Sign in with Apple)
ALLOWED_USERS_PARAM = "/mechanic/allowed-users"    # who may sign in: python -m mechanic_rag.auth allow <email>
REGCHECK_PARAM = "/mechanic/regcheck-username"


class AppStack(cdk.Stack):
    def __init__(self, scope: Construct, construct_id: str, *, bucket_name: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)
        index_name = self.node.try_get_context("indexName") or "starter_v3"
        # Haiku 4.5: the newest Claude this account is approved for (5.5 needs AWS sales sign-off).
        chat_model = self.node.try_get_context("chatModelId") or "au.anthropic.claude-haiku-4-5-20251001-v1:0"
        # Must match the model the index was built with (Cohere v3: 96 texts per call, see embed.py).
        embed_model = self.node.try_get_context("embedModelId") or "cohere.embed-english-v3"
        # On by default: Bedrock answers are live and a public URL could run up a bill.
        # Local testing without it: cdk deploy MechanicApp -c appPassword=off
        require_password = (self.node.try_get_context("appPassword") or "on") == "on"
        # Off by default: each plate lookup uses PlateAPI's monthly quota (20 free) or costs money.
        # Turn on with -c regoLookup=on; -c regoProvider=regcheck uses RegCheck (AUD 0.30, gives the VIN);
        # -c regoProvider=enquiry uses the public state registry enquiry page (no key, no per-lookup cost);
        # -c regoProvider=selector uses the selector site's JSON API (no key, covers all states).
        rego_lookup = self.node.try_get_context("regoLookup") == "on"
        rego_provider = self.node.try_get_context("regoProvider") or "plateapi"
        rego_param = {"plateapi": PLATEAPI_PARAM, "regcheck": REGCHECK_PARAM}.get(rego_provider)
        # Search results re-ordered by Cohere Rerank 3.5. Not offered in Sydney: the question and
        # ~30 manual passages per search go to rerankRegion (Tokyo). -c rerank=off keeps all in AU.
        rerank = (self.node.try_get_context("rerank") or "on") == "on"
        rerank_region = self.node.try_get_context("rerankRegion") or "ap-northeast-1"
        uploads = (self.node.try_get_context("uploads") or "on") == "on"
        # Add vehicles: any LEMON vehicle can be picked and indexed on request (needs uploads' queue).
        catalogue = uploads and (self.node.try_get_context("catalogue") or "on") == "on"
        # Answers streamed through the image's own runtime loop (app/runtime.py). -c stream=off goes back
        # to AWS's Python runtime and a buffered Function URL: the page still works, answers arrive whole.
        stream = (self.node.try_get_context("stream") or "on") == "on"
        bucket_arn = f"arn:aws:s3:::{bucket_name}"
        db_uri = f"s3://{bucket_name}/indexes/{index_name}"
        image_dir = str(RAG_DIR)

        fn = lambda_.DockerImageFunction(
            self,
            "Api",
            code=lambda_.DockerImageCode.from_image_asset(
                image_dir, platform=ecr_assets.Platform.LINUX_ARM64,
                entrypoint=["/var/lang/bin/python3", "-m", "mechanic_rag.app.runtime"] if stream else None),
            architecture=lambda_.Architecture.ARM_64,
            memory_size=3008,
            ephemeral_storage_size=cdk.Size.gibibytes(2),
            timeout=cdk.Duration.seconds(60),
            log_group=logs.LogGroup(self, "ApiLogs", retention=logs.RetentionDays.TWO_WEEKS,
                                    removal_policy=cdk.RemovalPolicy.DESTROY),
            environment={
                "DB_URI": db_uri,
                "LEMON_PAGES": f"s3://{bucket_name}/raw/lemon-manuals/lemon/pages.mtbl",
                "LEMON_IMAGES": f"s3://{bucket_name}/raw/lemon-manuals/lemon/images.mtbl",
                "MECHANIC_MTBL_INDEX_S3": f"s3://{bucket_name}/indexes/mtbl-index/",
                # Empty = no password (only with -c appPassword=off).
                "APP_PASSWORD_PARAM": PASSWORD_PARAM if require_password else "",
                "SESSION_SECRET_PARAM": SESSION_SECRET_PARAM,
                "ALLOWED_USERS_PARAM": ALLOWED_USERS_PARAM,
                "REGO_LOOKUP": "on" if rego_lookup else "off",
                "REGO_PROVIDER": rego_provider,
                "PLATEAPI_KEY_PARAM": PLATEAPI_PARAM if rego_lookup and rego_provider == "plateapi" else "",
                "REGCHECK_USERNAME_PARAM": REGCHECK_PARAM if rego_lookup and rego_provider == "regcheck" else "",
                # LanceDB's Rust S3 client otherwise probes EC2 instance metadata (absent in
                # Lambda) before using the function's credentials: ~45 s on cold start.
                "AWS_EC2_METADATA_DISABLED": "true",
                "CHAT_MODEL_ID": chat_model,
                "EMBED_MODEL_ID": embed_model,
                # Region for query embeddings (-c embedRegion=...); same model in any region.
                "EMBED_REGION": self.node.try_get_context("embedRegion") or self.region,
                "RERANK": "on" if rerank else "off",
                "RERANK_REGION": rerank_region,
            },
        )
        fn.add_to_role_policy(iam.PolicyStatement(
            actions=["s3:GetObject"],
            resources=[f"{bucket_arn}/indexes/*", f"{bucket_arn}/raw/lemon-manuals/lemon/*"]))
        fn.add_to_role_policy(iam.PolicyStatement(
            actions=["s3:ListBucket"], resources=[bucket_arn],
            conditions={"StringLike": {"s3:prefix": ["indexes/*"]}}))
        # Cross-region (au.) inference profiles need both the profile and the underlying models.
        # The stream action is for chat answers written as they arrive (ConverseStream).
        fn.add_to_role_policy(iam.PolicyStatement(
            actions=["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"],
            resources=[
                "arn:aws:bedrock:*::foundation-model/amazon.titan-embed-text-v2*",
                "arn:aws:bedrock:*::foundation-model/cohere.embed-*",
                "arn:aws:bedrock:*::foundation-model/anthropic.claude-*",
                *([f"arn:aws:bedrock:{rerank_region}::foundation-model/cohere.rerank-*"] if rerank else []),
                f"arn:aws:bedrock:{self.region}:{self.account}:inference-profile/*",
            ]))
        fn.add_to_role_policy(iam.PolicyStatement(
            actions=["ssm:GetParameter"],
            resources=[f"arn:aws:ssm:{self.region}:{self.account}:parameter{p}" for p in (PASSWORD_PARAM, SESSION_SECRET_PARAM, ALLOWED_USERS_PARAM, *([rego_param] if rego_lookup and rego_param else []))]))

        if uploads:
            self._uploads(fn, bucket_name=bucket_name, index_name=index_name, db_uri=db_uri, image_dir=image_dir,
                          embed_model=embed_model, chat_model=chat_model, catalogue=catalogue)

        # Keep one server warm: a new one takes ~10 s to open the index and the catalogue, which people
        # felt as searches that hang after the app sat idle. One tiny call every 5 minutes (a few cents a month).
        events.Rule(self, "KeepWarm", schedule=events.Schedule.rate(cdk.Duration.minutes(5)),
                    targets=[targets.LambdaFunction(fn, event=events.RuleTargetInput.from_object({"warm": True}),
                                                    retry_attempts=0)])

        url = fn.add_function_url(auth_type=lambda_.FunctionUrlAuthType.NONE,
                                  invoke_mode=lambda_.InvokeMode.RESPONSE_STREAM if stream else lambda_.InvokeMode.BUFFERED)
        cdk.CfnOutput(self, "AppUrl", value=url.url)
        cdk.CfnOutput(self, "FunctionName", value=fn.function_name)

    def _uploads(self, api: lambda_.Function, *, bucket_name: str, index_name: str, db_uri: str, image_dir: str,
                 embed_model: str, chat_model: str, catalogue: bool) -> None:
        bucket_arn = f"arn:aws:s3:::{bucket_name}"
        dlq = sqs.Queue(self, "UploadJobsDlq", fifo=True, retention_period=cdk.Duration.days(14))
        # One message group: jobs run one at a time, so the index has a single writer.
        queue = sqs.Queue(self, "UploadJobs", fifo=True, visibility_timeout=cdk.Duration.minutes(16),
                          retention_period=cdk.Duration.days(4),
                          dead_letter_queue=sqs.DeadLetterQueue(queue=dlq, max_receive_count=2))
        worker = lambda_.DockerImageFunction(
            self,
            "UploadWorker",
            code=lambda_.DockerImageCode.from_image_asset(image_dir, platform=ecr_assets.Platform.LINUX_ARM64,
                                                          cmd=["mechanic_rag.app.worker.handler"]),
            architecture=lambda_.Architecture.ARM_64,
            memory_size=3008,
            ephemeral_storage_size=cdk.Size.gibibytes(4),
            timeout=cdk.Duration.minutes(15),
            log_group=logs.LogGroup(self, "UploadWorkerLogs", retention=logs.RetentionDays.TWO_WEEKS,
                                    removal_policy=cdk.RemovalPolicy.DESTROY),
            environment={
                "DB_URI": db_uri,
                "UPLOAD_BUCKET": bucket_name,
                "UPLOAD_QUEUE_URL": queue.queue_url,
                "EMBED_MODEL_ID": embed_model,
                "EMBED_REGION": self.node.try_get_context("embedRegion") or self.region,
                "CHAT_MODEL_ID": chat_model,  # reads the PDF's opening pages to name the vehicle
                # Every vector made so far (by text hash): reused, and kept as jobs go, so a resumed job
                # pays for nothing twice. Background embedding is spread over two regions, each paced.
                "VECTOR_STORE": f"s3://{bucket_name}/vectors",
                "BULK_EMBED_REGIONS": self.node.try_get_context("bulkEmbedRegions") or f"us-east-1,{self.region}",
                # Tokens a minute per region; quota is 300k. Half quota (150000) while a new region beds in.
                "BULK_EMBED_TPM": str(self.node.try_get_context("bulkEmbedTpm") or 200000),
                "AWS_EC2_METADATA_DISABLED": "true",
                "MECHANIC_RAG_CACHE": "/tmp/mechanic-rag",
            },
        )
        worker.add_event_source(event_sources.SqsEventSource(queue, batch_size=1))
        queue.grant_send_messages(worker)  # long OCR jobs queue themselves again
        worker.add_to_role_policy(iam.PolicyStatement(  # Delete: a removed manual's files go too
            actions=["s3:GetObject", "s3:PutObject", "s3:DeleteObject"], resources=[f"{bucket_arn}/uploads/*"]))
        # LanceDB writes new data files and versions, and later removes old ones.
        worker.add_to_role_policy(iam.PolicyStatement(
            actions=["s3:GetObject", "s3:PutObject", "s3:DeleteObject"], resources=[f"{bucket_arn}/indexes/{index_name}/*"]))
        worker.add_to_role_policy(iam.PolicyStatement(
            actions=["s3:GetObject", "s3:PutObject", "s3:DeleteObject"], resources=[f"{bucket_arn}/vectors/*"]))
        worker.add_to_role_policy(iam.PolicyStatement(
            actions=["s3:ListBucket"], resources=[bucket_arn],
            conditions={"StringLike": {"s3:prefix": [f"indexes/{index_name}/*", "uploads/*", "vectors/*", "vectors"]}}))
        worker.add_to_role_policy(iam.PolicyStatement(
            actions=["bedrock:InvokeModel"], resources=["arn:aws:bedrock:*::foundation-model/cohere.embed-*",
                                                        "arn:aws:bedrock:*::foundation-model/amazon.titan-embed-text-v2*",
                                                        "arn:aws:bedrock:*::foundation-model/anthropic.claude-*",
                                                        f"arn:aws:bedrock:{self.region}:{self.account}:inference-profile/*"]))
        worker.add_to_role_policy(iam.PolicyStatement(  # Textract has no resource-level permissions
            actions=["textract:StartDocumentTextDetection", "textract:GetDocumentTextDetection"], resources=["*"]))

        api.add_environment("UPLOAD_BUCKET", bucket_name)
        api.add_environment("UPLOAD_QUEUE_URL", queue.queue_url)
        queue.grant_send_messages(api)
        # PutObject also signs the browser's presigned form; GetObject serves pages and the PDF link.
        api.add_to_role_policy(iam.PolicyStatement(
            actions=["s3:GetObject", "s3:PutObject"], resources=[f"{bucket_arn}/uploads/*"]))
        api.add_to_role_policy(iam.PolicyStatement(
            actions=["s3:ListBucket"], resources=[bucket_arn], conditions={"StringLike": {"s3:prefix": ["uploads/*"]}}))
        # Thumbs up/down on answers (rag/src/mechanic_rag/feedback.py): write-only from the app.
        api.add_to_role_policy(iam.PolicyStatement(actions=["s3:PutObject"], resources=[f"{bucket_arn}/feedback/*"]))
        # Sign-ins waiting for approval (auth.note_request; `python -m mechanic_rag.auth requests`).
        # ListBucket on the prefix makes a first sign-in read as "no such key" rather than "access denied".
        api.add_to_role_policy(iam.PolicyStatement(
            actions=["s3:GetObject", "s3:PutObject"], resources=[f"{bucket_arn}/auth/requests/*"]))
        api.add_to_role_policy(iam.PolicyStatement(
            actions=["s3:ListBucket"], resources=[bucket_arn], conditions={"StringLike": {"s3:prefix": ["auth/requests/*"]}}))
        cdk.CfnOutput(self, "UploadQueueUrl", value=queue.queue_url)
        if catalogue:
            self._catalogue(api, worker, bucket_name=bucket_name)

    def _catalogue(self, api: lambda_.Function, worker: lambda_.Function, *, bucket_name: str) -> None:
        """Add vehicles (rag/src/mechanic_rag/catalogue.py): the API searches the LEMON catalogue and
        queues jobs; the worker reads a vehicle's manual from LEMON, embeds what is new (reusing the
        vector store) and adds it to the live index. Catalogue file: catalogue/lemon.json.gz, built with
        python -m mechanic_rag.catalogue build --out s3://<bucket>/catalogue/lemon.json.gz"""
        bucket_arn = f"arn:aws:s3:::{bucket_name}"
        uri = f"s3://{bucket_name}/catalogue/lemon.json.gz"
        api.add_environment("CATALOGUE_URI", uri)
        api.add_to_role_policy(iam.PolicyStatement(
            actions=["s3:GetObject"], resources=[f"{bucket_arn}/catalogue/lemon.json.gz", f"{bucket_arn}/catalogue/jobs/*"]))
        api.add_to_role_policy(iam.PolicyStatement(actions=["s3:PutObject"], resources=[f"{bucket_arn}/catalogue/jobs/*"]))
        api.add_to_role_policy(iam.PolicyStatement(
            actions=["s3:ListBucket"], resources=[bucket_arn], conditions={"StringLike": {"s3:prefix": ["catalogue/jobs/*"]}}))
        for k, v in {"CATALOGUE_URI": uri,
                     "LEMON_PAGES": f"s3://{bucket_name}/raw/lemon-manuals/lemon/pages.mtbl",
                     "MECHANIC_MTBL_INDEX_S3": f"s3://{bucket_name}/indexes/mtbl-index/",
                     }.items():
            worker.add_environment(k, v)
        worker.add_to_role_policy(iam.PolicyStatement(
            actions=["s3:GetObject"], resources=[f"{bucket_arn}/raw/lemon-manuals/lemon/*", f"{bucket_arn}/indexes/mtbl-index/*"]))
        worker.add_to_role_policy(iam.PolicyStatement(
            actions=["s3:GetObject", "s3:PutObject", "s3:DeleteObject"], resources=[f"{bucket_arn}/catalogue/*"]))
        worker.add_to_role_policy(iam.PolicyStatement(
            actions=["s3:ListBucket"], resources=[bucket_arn],
            conditions={"StringLike": {"s3:prefix": ["catalogue/*", "indexes/mtbl-index/*"]}}))
