import os
import sys
import oci

ARM_SHAPE = "VM.Standard.A1.Flex"
ARM_DISPLAY_NAME = "tradesim-arm"
ARM_VNIC_NAME = "tradesim-arm-vnic"
ARM_OCPUS = 1.0
ARM_MEMORY_GB = 6.0


def set_output(name, value):
    github_output = os.environ.get("GITHUB_OUTPUT")
    if github_output:
        with open(github_output, "a", encoding="utf-8") as f:
            f.write(f"{name}={value}\n")


def is_retryable_error(error):
    msg = (error.message or "").lower()
    if error.status == 429:
        return True
    if error.status == 500 and ("out of host capacity" in msg or "out of capacity" in msg):
        return True
    return False


def get_ubuntu_image_id(compute, compartment_id, shape):
    images = compute.list_images(
        compartment_id=compartment_id,
        operating_system="Canonical Ubuntu",
        operating_system_version="24.04",
        shape=shape,
        sort_by="TIMECREATED",
        sort_order="DESC",
    ).data
    standard_images = [img for img in images if "Minimal" not in img.display_name]
    if not standard_images:
        print(f"No Canonical Ubuntu 24.04 image found for {shape}.", flush=True)
        sys.exit(1)
    return standard_images[0].id


def launch_arm_vm(compute, ad_name, compartment_id, subnet_id, ssh_public_key):
    image_id = get_ubuntu_image_id(compute, compartment_id, ARM_SHAPE)
    details = oci.core.models.LaunchInstanceDetails(
        availability_domain=ad_name,
        compartment_id=compartment_id,
        display_name=ARM_DISPLAY_NAME,
        shape=ARM_SHAPE,
        shape_config=oci.core.models.LaunchInstanceShapeConfigDetails(
            ocpus=ARM_OCPUS,
            memory_in_gbs=ARM_MEMORY_GB,
        ),
        create_vnic_details=oci.core.models.CreateVnicDetails(
            subnet_id=subnet_id,
            assign_public_ip=True,
            display_name=ARM_VNIC_NAME,
        ),
        source_details=oci.core.models.InstanceSourceViaImageDetails(
            source_type="image",
            image_id=image_id,
        ),
        metadata={"ssh_authorized_keys": ssh_public_key},
    )

    try:
        response = compute.launch_instance(details)
        print(
            f"ACCEPTED: Launch request for {ARM_DISPLAY_NAME} ({ARM_SHAPE}) accepted (PROVISIONING). "
            f"Instance OCID: {response.data.id}",
            flush=True,
        )
        return True
    except oci.exceptions.ServiceError as e:
        if is_retryable_error(e):
            print(f"{ARM_SHAPE} ({ARM_DISPLAY_NAME}) unavailable in {ad_name} ({e.status}: {e.message}).", flush=True)
            return False
        print(f"OCI API Error for {ARM_SHAPE} ({e.status} - {e.code}): {e.message}", flush=True)
        sys.exit(1)


def main():
    tenancy_id = os.environ["OCI_TENANCY_OCID"].strip()
    subnet_id = os.environ["OCI_SUBNET_OCID"].strip()
    ssh_public_key = os.environ["SSH_PUBLIC_KEY"].strip()
    run_number = int(os.environ.get("GITHUB_RUN_NUMBER", "0"))

    config = {
        "user": os.environ["OCI_USER_OCID"].strip(),
        "key_file": "/tmp/oci_api_key.pem",
        "fingerprint": os.environ["OCI_FINGERPRINT"].strip(),
        "tenancy": tenancy_id,
        "region": "ap-mumbai-1",
    }
    oci.config.validate_config(config)

    identity = oci.identity.IdentityClient(config)
    compute = oci.core.ComputeClient(config)

    all_instances = compute.list_instances(compartment_id=tenancy_id).data
    active = [i for i in all_instances if i.lifecycle_state not in ("TERMINATED", "TERMINATING")]
    active_arm = [i for i in active if i.shape == ARM_SHAPE]
    running_arm = [i for i in active_arm if i.lifecycle_state == "RUNNING"]

    if len(running_arm) >= 1:
        print(f"CONFIRMED RUNNING: ARM instance {running_arm[0].display_name} is live!", flush=True)
        set_output("claimed", "true")
        sys.exit(0)

    if len(active_arm) >= 1:
        print(
            f"ARM instance {active_arm[0].display_name} is currently {active_arm[0].lifecycle_state}. "
            "Waiting for RUNNING before disabling workflow.",
            flush=True,
        )
        set_output("claimed", "false")
        sys.exit(0)

    ad_name = identity.list_availability_domains(tenancy_id).data[0].name
    print(f"Run #{run_number}: trying {ARM_SHAPE} ({ARM_DISPLAY_NAME})...", flush=True)
    launch_arm_vm(compute, ad_name, tenancy_id, subnet_id, ssh_public_key)

    print(
        f"Current status -> ARM running: {len(running_arm)}/1 (active: {len(active_arm)}). "
        "Keeping workflow active until confirmed RUNNING.",
        flush=True,
    )
    set_output("claimed", "false")


if __name__ == "__main__":
    main()
