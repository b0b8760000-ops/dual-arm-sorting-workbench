"""Read the current Cartesian pose of the right Mirobot without moving it."""

import argparse


RIGHT_ARM_PORT = "COM5"


def is_confirmed(text):
    return text.strip().lower() == "yes"


def format_pose(pose):
    return (
        f"X={pose.x:.2f} mm | Y={pose.y:.2f} mm | Z={pose.z:.2f} mm | "
        f"A={pose.a:.2f} deg | B={pose.b:.2f} deg | C={pose.c:.2f} deg"
    )


def disconnect_arm(arm):
    arm.disconnect()


def main():
    parser = argparse.ArgumentParser(description="Read the right Mirobot Cartesian pose without sending movement commands.")
    parser.add_argument("--port", default=RIGHT_ARM_PORT, help="Serial port; default is COM5 for the right arm")
    args = parser.parse_args()

    print("RIGHT ARM Cartesian status reader")
    print(f"Port: {args.port}")
    print("This program only sends the status query '?'. It does not unlock, home, change mode, or move the arm.")
    ready = input("Read current status only? Type yes to connect: ")
    if not is_confirmed(ready):
        print("Cancelled. No serial connection was opened.")
        return

    from wlkata_mirobot import WlkataMirobot

    arm = WlkataMirobot(portname=args.port, debug=True)
    try:
        status = arm.get_status(disable_debug=True)
        print("Controller state:", status.state)
        print("Current Cartesian pose:")
        print(format_pose(status.cartesian))
        print("No motion command was sent.")
    finally:
        disconnect_arm(arm)


if __name__ == "__main__":
    main()
