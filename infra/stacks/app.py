"""The web app + API: one arm64 Lambda (container image) behind a Function URL.

Nothing runs between requests: no API Gateway, NAT, database or server. The Lambda reads
the LanceDB index and LEMON pages straight from S3 and calls Bedrock (Cohere Embed for query
vectors, Claude for answers). The API sits behind a shared password stored as a
SecureString in Parameter Store (on by default; -c appPassword=off removes it). Create it once:

    aws ssm put-parameter --name /mechanic/app-password --type SecureString --value '<password>'

Context: indexName (default starter_v2: the 10-vehicle Cohere index, shared text kept per article), chatModelId, embedModelId, appPassword (on/off),
rerank (on/off, default on: Cohere Rerank 3.5 re-orders search results; it runs in rerankRegion,
default ap-northeast-1, as Bedrock has no reranker in ap-southeast-2).
"""

from pathlib import Path

import aws_cdk as cdk
from aws_cdk import aws_ecr_assets as ecr_assets
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from constructs import Construct

RAG_DIR = Path(__file__).resolve().parents[2] / "rag"
PASSWORD_PARAM = "/mechanic/app-password"
# CarRegistrationAPI (RegCheck) username for plate lookups, a SecureString created by hand.
REGCHECK_PARAM = "/mechanic/regcheck-username"


class AppStack(cdk.Stack):
    def __init__(self, scope: Construct, construct_id: str, *, bucket_name: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)
        index_name = self.node.try_get_context("indexName") or "starter_v2"
        # Haiku 4.5: the newest Claude this account is approved for (5.5 needs AWS sales sign-off).
        chat_model = self.node.try_get_context("chatModelId") or "au.anthropic.claude-haiku-4-5-20251001-v1:0"
        # Must match the model the index was built with (Cohere v3: 96 texts per call, see embed.py).
        embed_model = self.node.try_get_context("embedModelId") or "cohere.embed-english-v3"
        # On by default: Bedrock answers are live and a public URL could run up a bill.
        # Local testing without it: cdk deploy MechanicApp -c appPassword=off
        require_password = (self.node.try_get_context("appPassword") or "on") == "on"
        # Off by default: each plate lookup costs AUD 0.30. Turn on with -c regoLookup=on.
        rego_lookup = self.node.try_get_context("regoLookup") == "on"
        # Search results re-ordered by Cohere Rerank 3.5. Not offered in Sydney: the question and
        # ~30 manual passages per search go to rerankRegion (Tokyo). -c rerank=off keeps all in AU.
        rerank = (self.node.try_get_context("rerank") or "on") == "on"
        rerank_region = self.node.try_get_context("rerankRegion") or "ap-northeast-1"
        bucket_arn = f"arn:aws:s3:::{bucket_name}"

        fn = lambda_.DockerImageFunction(
            self,
            "Api",
            code=lambda_.DockerImageCode.from_image_asset(str(RAG_DIR), platform=ecr_assets.Platform.LINUX_ARM64),
            architecture=lambda_.Architecture.ARM_64,
            memory_size=3008,
            ephemeral_storage_size=cdk.Size.gibibytes(2),
            timeout=cdk.Duration.seconds(60),
            log_group=logs.LogGroup(self, "ApiLogs", retention=logs.RetentionDays.TWO_WEEKS,
                                    removal_policy=cdk.RemovalPolicy.DESTROY),
            environment={
                "DB_URI": f"s3://{bucket_name}/indexes/{index_name}",
                "LEMON_PAGES": f"s3://{bucket_name}/raw/lemon-manuals/lemon/pages.mtbl",
                "LEMON_IMAGES": f"s3://{bucket_name}/raw/lemon-manuals/lemon/images.mtbl",
                "MECHANIC_MTBL_INDEX_S3": f"s3://{bucket_name}/indexes/mtbl-index/",
                # Empty = no password (only with -c appPassword=off).
                "APP_PASSWORD_PARAM": PASSWORD_PARAM if require_password else "",
                "REGO_LOOKUP": "on" if rego_lookup else "off",
                "REGCHECK_USERNAME_PARAM": REGCHECK_PARAM if rego_lookup else "",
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
        fn.add_to_role_policy(iam.PolicyStatement(
            actions=["bedrock:InvokeModel"],
            resources=[
                "arn:aws:bedrock:*::foundation-model/amazon.titan-embed-text-v2*",
                "arn:aws:bedrock:*::foundation-model/cohere.embed-*",
                "arn:aws:bedrock:*::foundation-model/anthropic.claude-*",
                *([f"arn:aws:bedrock:{rerank_region}::foundation-model/cohere.rerank-*"] if rerank else []),
                f"arn:aws:bedrock:{self.region}:{self.account}:inference-profile/*",
            ]))
        fn.add_to_role_policy(iam.PolicyStatement(
            actions=["ssm:GetParameter"],
            resources=[f"arn:aws:ssm:{self.region}:{self.account}:parameter{p}" for p in (PASSWORD_PARAM, *([REGCHECK_PARAM] if rego_lookup else []))]))

        url = fn.add_function_url(auth_type=lambda_.FunctionUrlAuthType.NONE)
        cdk.CfnOutput(self, "AppUrl", value=url.url)
        cdk.CfnOutput(self, "FunctionName", value=fn.function_name)
