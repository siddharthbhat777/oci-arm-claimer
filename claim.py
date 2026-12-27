import os
import sys
import oci

ARM_SHAPE = "VM.Standard.A1.Flex"
AMD_SHAPE = "VM.Standard.E2.1.Micro"
AMD_TARGETS = [
    ("tradesim-db", "tradesim-db-vnic"),
    ("tradesim-app", "tradesim-app-vnic"),
]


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


def launch_vm(compute, ad_name, compartment_id, subnet_id, ssh_public_key, display_name, vnic_name, shape):
    image_id = get_ubuntu_image_id(compute, compartment_id, shape)
    kwargs = {
        "availability_domain": ad_name,
        "compartment_id": compartment_id,
        "display_name": display_name,
        "shape": shape,
        "create_vnic_details": oci.core.models.CreateVnicDetails(
            subnet_id=subnet_id,
            assign_public_ip=True,
            display_name=vnic_name,
        ),
        "source_details": oci.core.models.InstanceSourceViaImageDetails(
            source_type="image",
            image_id=image_id,
        ),
        "metadata": {"ssh_authorized_keys": ssh_public_key},
    }
    if shape == ARM_SHAPE:
        kwargs["shape_config"] = oci.core.models.LaunchInstanceShapeConfigDetails(
            ocpus=1.0,
            memory_in_gbs=6.0,
        )

    try:
        response = compute.launch_instance(oci.core.models.LaunchInstanceDetails(**kwargs))
        print(
            f"ACCEPTED: Launch request for {display_name} ({shape}) accepted (PROVISIONING). "
            f"Instance OCID: {response.data.id}",
            flush=True,
        )
        return True
    except oci.exceptions.ServiceError as e:
        if is_retryable_error(e):
            print(f"{shape} ({display_name}) unavailable in {ad_name} ({e.status}: {e.message}).", flush=True)
            return False
        print(f"OCI API Error for {shape} ({e.status} - {e.code}): {e.message}", flush=True)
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
    active_amd = [i for i in active if i.shape == AMD_SHAPE]

    running_arm = [i for i in active_arm if i.lifecycle_state == "RUNNING"]
    running_amd = [i for i in active_amd if i.lifecycle_state == "RUNNING"]

    if len(running_arm) >= 1:
        print(f"CONFIRMED RUNNING: ARM instance {running_arm[0].display_name} is live!", flush=True)
        if active_amd:
            leftover = ", ".join(i.display_name for i in active_amd)
            print(f"Note: Existing AMD instance(s) ({leftover}) were kept untouched for manual cleanup.", flush=True)
        set_output("claimed", "true")
        sys.exit(0)

    if len(running_amd) >= 2:
        names = ", ".join(i.display_name for i in running_amd)
        print(f"CONFIRMED RUNNING: Both AMD instances ({names}) are live!", flush=True)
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

    if len(active_amd) >= 2:
        states = ", ".join(f"{i.display_name}={i.lifecycle_state}" for i in active_amd)
        print(
            f"2 AMD instances already exist ({states}). "
            "Waiting for both to reach RUNNING before disabling workflow.",
            flush=True,
        )
        set_output("claimed", "false")
        sys.exit(0)

    ad_name = identity.list_availability_domains(tenancy_id).data[0].name

    if run_number % 2 == 0:
        print(f"Run #{run_number} (even): trying {ARM_SHAPE} (tradesim-app)...", flush=True)
        launch_vm(compute, ad_name, tenancy_id, subnet_id, ssh_public_key, "tradesim-app", "tradesim-app-vnic", ARM_SHAPE)
    else:
        amd_names = {i.display_name for i in active_amd}
        next_target = next(((d, v) for d, v in AMD_TARGETS if d not in amd_names), None)
        if next_target:
            display_name, vnic_name = next_target
            print(f"Run #{run_number} (odd): trying {AMD_SHAPE} ({display_name})...", flush=True)
            launch_vm(compute, ad_name, tenancy_id, subnet_id, ssh_public_key, display_name, vnic_name, AMD_SHAPE)

    print(
        f"Current status -> ARM running: {len(running_arm)}/1 (active: {len(active_arm)}), "
        f"AMD running: {len(running_amd)}/2 (active: {len(active_amd)}). "
        "Keeping workflow active until confirmed RUNNING.",
        flush=True,
    )
    set_output("claimed", "false")


if __name__ == "__main__":
    main()
