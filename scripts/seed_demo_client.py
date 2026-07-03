"""DEPRECATED — client management is now done via clients.csv in the project root.

See clients.csv for the current demo client and the column format.
This script is kept so any existing scheduled references do not hard-fail;
it prints a notice and exits cleanly.
"""


def main() -> None:
    print(
        "seed_demo_client.py is deprecated.\n"
        "To add or update clients, edit clients.csv in the project root.\n"
        "The pipeline syncs that file automatically on every run."
    )


if __name__ == "__main__":
    main()
