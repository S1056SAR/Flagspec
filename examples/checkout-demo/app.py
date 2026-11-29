import sys
from flagsmith import Flagsmith

client = Flagsmith(environment_key="demo_env", enable_events=True)


def handle_checkout(user_id: str, session_id: str) -> str:
    # Bug 1 (FS002): exposure tracks `user_id`, conversion tracks `session_id`
    flag = client.get_experiment_flag("checkout_cta_copy", identifier=user_id)
    # Bug 2 (FS004): case mismatch vs metric `checkout_completed`
    client.track_event("Checkout_Completed", identifier=session_id)
    return str(flag.value)


def main() -> None:
    handle_checkout("user_42", "sess_999")
    # Bug 3 (FS005): exits before buffered SDK events flush
    sys.exit(0)


if __name__ == "__main__":
    main()