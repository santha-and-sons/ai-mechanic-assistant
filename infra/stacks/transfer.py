"""Temporary torrent-to-S3 transfer box.

S3 cannot fetch a torrent itself, so a short-lived EC2 instance in Sydney
downloads the torrent onto a local disk and syncs it to s3://<bucket>/raw/<dataset>/.
Nothing passes through the Mac. Data into AWS is free; upload to other peers is
billed as internet egress, so seeding is disabled and upload is capped.

Deploy only for a transfer run, then `cdk destroy MechanicTransfer`. The instance
terminates itself (and deletes its disk) when a run finishes; the VPC, role and
security group left behind cost nothing.

Start a run (via SSM):
  systemd-run --unit=transfer /opt/transfer/run.sh https://lemon-manuals.la/lemon-manuals.torrent charm,lemon

Or let the box start a job itself at boot: `-c transferJob=charm` runs transfer_charm.sh
(libtorrent, from s3://<bucket>/raw/_torrents/lemon-manuals.torrent). Changing the job
replaces the instance, so a redeploy after a finished run starts a fresh box.

Context (cdk.json or -c):
  transferDiskGiB   working disk size, default 1000 (needs to hold one batch)
  transferInstance  instance type, default m7g.large
  transferJob       optional job started at boot: "lemon" or "charm"
"""

from pathlib import Path

import aws_cdk as cdk
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_iam as iam
from constructs import Construct

UBUNTU_ARM64 = "/aws/service/canonical/ubuntu/server/24.04/stable/current/arm64/hvm/ebs-gp3/ami-id"
SCRIPT = Path(__file__).with_name("transfer_run.sh")
HERE = Path(__file__).parent


class TransferStack(cdk.Stack):
    def __init__(self, scope: Construct, construct_id: str, *, bucket_name: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)
        disk_gib = int(self.node.try_get_context("transferDiskGiB") or 1000)
        instance_type = self.node.try_get_context("transferInstance") or "m7g.large"
        job = self.node.try_get_context("transferJob") or ""

        # One public subnet, no NAT gateway (no hourly NAT cost).
        vpc = ec2.Vpc(
            self,
            "Vpc",
            # Explicit AZ: synth runs without AWS credentials, so CDK cannot look zones up.
            availability_zones=[f"{self.region}a"],
            nat_gateways=0,
            subnet_configuration=[ec2.SubnetConfiguration(name="public", subnet_type=ec2.SubnetType.PUBLIC)],
        )
        # Admin access is through SSM Session Manager only (no SSH). The only inbound
        # port is BitTorrent 6881, so peers can connect in; without it the box is
        # "unconnectable" and download speed drops to about 1 MB/s.
        sg = ec2.SecurityGroup(self, "Sg", vpc=vpc, allow_all_outbound=True, description="torrent transfer, egress only")
        sg.add_ingress_rule(ec2.Peer.any_ipv4(), ec2.Port.tcp(6881), "BitTorrent incoming peers")
        sg.add_ingress_rule(ec2.Peer.any_ipv4(), ec2.Port.udp(6881), "BitTorrent incoming peers")

        role = iam.Role(
            self,
            "Role",
            assumed_by=iam.ServicePrincipal("ec2.amazonaws.com"),
            managed_policies=[iam.ManagedPolicy.from_aws_managed_policy_name("AmazonSSMManagedInstanceCore")],
        )
        role.add_to_policy(
            iam.PolicyStatement(
                actions=["s3:PutObject", "s3:GetObject", "s3:AbortMultipartUpload"],
                resources=[f"arn:aws:s3:::{bucket_name}/raw/*"],
            )
        )
        role.add_to_policy(
            iam.PolicyStatement(
                actions=["s3:ListBucket"],
                resources=[f"arn:aws:s3:::{bucket_name}"],
                conditions={"StringLike": {"s3:prefix": ["raw/*"]}},
            )
        )

        user_data = ec2.UserData.for_linux()
        run_script = SCRIPT.read_text().replace("__BUCKET__", bucket_name)
        user_data.add_commands(
            "set -eux",
            "apt-get update -y",
            "DEBIAN_FRONTEND=noninteractive apt-get install -y aria2 unzip jq",
            "snap install aws-cli --classic",
            # Mount the data disk (the largest disk) at /data.
            "DEV=$(lsblk -dpnbo NAME,SIZE,TYPE | awk '$3==\"disk\"' | sort -k2 -n | tail -1 | awk '{print $1}')",
            "mkfs.ext4 -F -m 0 $DEV && mkdir -p /data && mount -o noatime $DEV /data",
            "mkdir -p /opt/transfer",
            "cat > /opt/transfer/run.sh <<'SCRIPT_EOF'\n" + run_script + "\nSCRIPT_EOF",
            "chmod +x /opt/transfer/run.sh",
        )
        if job:
            job_script = (HERE / f"transfer_{job}.sh").read_text().replace("__BUCKET__", bucket_name)
            user_data.add_commands(
                "cat > /opt/transfer/transfer_lt.py <<'LT_EOF'\n" + (HERE / "transfer_lt.py").read_text() + "\nLT_EOF",
                f"cat > /opt/transfer/{job}.sh <<'JOB_EOF'\n" + job_script + "\nJOB_EOF",
                f"chmod +x /opt/transfer/{job}.sh",
                f"systemd-run --unit=transfer-{job} /opt/transfer/{job}.sh",
            )

        instance = ec2.Instance(
            self,
            "Box",
            vpc=vpc,
            vpc_subnets=ec2.SubnetSelection(subnet_type=ec2.SubnetType.PUBLIC),
            instance_type=ec2.InstanceType(instance_type),
            machine_image=ec2.MachineImage.from_ssm_parameter(UBUNTU_ARM64, os=ec2.OperatingSystemType.LINUX),
            security_group=sg,
            role=role,
            user_data=user_data,
            user_data_causes_replacement=True,
            require_imdsv2=True,
            # Powering off at the end of a run terminates the box and deletes its disk,
            # so nothing keeps billing if `cdk destroy` is forgotten.
            instance_initiated_shutdown_behavior=ec2.InstanceInitiatedShutdownBehavior.TERMINATE,
            block_devices=[
                ec2.BlockDevice(device_name="/dev/sda1", volume=ec2.BlockDeviceVolume.ebs(20, volume_type=ec2.EbsDeviceVolumeType.GP3, encrypted=True)),
                ec2.BlockDevice(
                    device_name="/dev/sdf",
                    volume=ec2.BlockDeviceVolume.ebs(disk_gib, volume_type=ec2.EbsDeviceVolumeType.GP3, encrypted=True, delete_on_termination=True),
                ),
            ],
        )

        cdk.CfnOutput(self, "InstanceId", value=instance.instance_id)
        cdk.CfnOutput(
            self,
            "Connect",
            value=f"aws ssm start-session --region {self.region} --target {instance.instance_id}",
        )
