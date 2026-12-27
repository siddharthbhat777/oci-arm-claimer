import os
import sys
import time
import oci

ARM_SHAPE = "VM.Standard.A1.Flex"
AMD_SHAPE = "VM.Standard.E2.1.Micro"
LAUNCH_COOLDOWN_SECONDS = 65
AMD_TARGETS = [
    ("tradesim-db", "tradesim-db-vnic"),
    ("tradesim-app-amd", "tradesim-app-amd-vnic"),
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
        print(f"SUCCESS: Claimed {display_name} ({shape})! Instance OCID: {response.data.id}", flush=True)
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

    if len(active_arm) >= 1:
        print(f"ARM instance already exists: {active_arm[0].display_name} ({active_arm[0].lifecycle_state}).", flush=True)
        set_output("claimed", "true")
        sys.exit(0)

    if len(active_amd) >= 2:
        names = ", ".join(i.display_name for i in active_amd)
        print(f"2 AMD instances already exist: {names}.", flush=True)
        set_output("claimed", "true")
        sys.exit(0)

    ad_name = identity.list_availability_domains(tenancy_id).data[0].name

    if launch_vm(compute, ad_name, tenancy_id, subnet_id, ssh_public_key, "tradesim-app", "tradesim-app-vnic", ARM_SHAPE):
        if active_amd:
            leftover = ", ".join(i.display_name for i in active_amd)
            print(f"Note: Existing AMD instance(s) ({leftover}) were kept untouched. You can delete them manually.", flush=True)
        set_output("claimed", "true")
        sys.exit(0)

    print(f"Waiting {LAUNCH_COOLDOWN_SECONDS}s before trying {AMD_SHAPE} to avoid OCI rate limits...", flush=True)
    time.sleep(LAUNCH_COOLDOWN_SECONDS)

    amd_names = {i.display_name for i in active_amd}
    amd_count = len(active_amd)

    for display_name, vnic_name in AMD_TARGETS:
        if amd_count >= 2:
            break
        if display_name in amd_names:
            continue

        claimed_amd = launch_vm(
            compute, ad_name, tenancy_id, subnet_id, ssh_public_key, display_name, vnic_name, AMD_SHAPE
        )
        if claimed_amd:
            amd_count += 1
            amd_names.add(display_name)
            if amd_count >= 2:
                print("SUCCESS: Both AMD Micro instances are now claimed.", flush=True)
                set_output("claimed", "true")
                sys.exit(0)
            print(f"Claimed 1 of 2 AMD instances. Waiting {LAUNCH_COOLDOWN_SECONDS}s before trying the second AMD instance...", flush=True)
            time.sleep(LAUNCH_COOLDOWN_SECONDS)
        else:
            break

    print(f"Current progress -> ARM: 0/1, AMD: {amd_count}/2. Will retry on next schedule.", flush=True)
    set_output("claimed", "false")


if __name__ == "__main__":
    main()
