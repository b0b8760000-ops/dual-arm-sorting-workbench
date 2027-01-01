"""Jog the homed right Mirobot in small relative Cartesian increments."""

import argparse
import math

from right_arm_cartesian_status import RIGHT_ARM_PORT, format_pose, is_confirmed


SPEED_MM_PER_MIN = 500
MAX_INCREMENT_MM = 20.0


def is_idle_state(state):
    if state is None:
        return True
    s = str(state).lower().strip()
    return s in ("idle", "idlestate", "0", "1", "ok", "ready")


class CartesianJogError(ValueError):
    """Raised when a Cartesian jog command is unsafe or invalid."""


def parse_jog(text):
    parts = text.strip().split()
    if len(parts) != 2:
        raise CartesianJogError("Use x 2, y -2, or z 2. Maximum one move is 20 mm.")
    axis = parts[0].upper()
    if axis not in {"X", "Y", "Z"}:
        raise CartesianJogError("Only Cartesian X, Y, and Z jogs are allowed.")
    try:
        increment = float(parts[1])
    except ValueError as error:
        raise CartesianJogError("The increment must be a number in mm.") from error
    if not math.isfinite(increment) or increment == 0 or abs(increment) > MAX_INCREMENT_MM:
        raise CartesianJogError("Each increment must be more than 0 and no greater than 20 mm.")
    return axis, increment


def format_jog_command(axis, increment):
    return f"M20 G91 G1 {axis}{increment:g} F{SPEED_MM_PER_MIN}"


def print_status(arm):
    status = arm.get_status(disable_debug=True)
    print("Controller state:", status.state)
    print("Current Cartesian pose:")
    print(format_pose(status.cartesian))


def main():
    parser = argparse.ArgumentParser(description="Jog a previously homed right Mirobot in safe 20 mm Cartesian increments.")
    parser.add_argument("--port", default=RIGHT_ARM_PORT, help="Serial port; default is COM5 for the right arm")
    args = parser.parse_args()

    print("RIGHT ARM Cartesian jog")
    print(f"Port: {args.port}; maximum increment: {MAX_INCREMENT_MM:g} mm; speed: {SPEED_MM_PER_MIN} mm/min")
    print("Use only after the right arm has been homed. Commands: x 2, y -2, z 2, status, q")
    print("The pump remains off. This tool does not home the arm.")
    ready = input("Movement area clear and arm already homed? Type yes to connect: ")
    if not is_confirmed(ready):
        print("Cancelled. No command was sent.")
        return

    from wlkata_mirobot import WlkataMirobot

    arm = WlkataMirobot(portname=args.port, debug=True)
    try:
        print_status(arm)
        while True:
            entered = input("Jog command: ").strip()
            if entered.lower() in {"q", "quit", "exit"}:
                print("Jog tool closed. No further motion commands were sent.")
                break
            if entered.lower() == "status":
                print_status(arm)
                continue
            try:
                axis, increment = parse_jog(entered)
            except CartesianJogError as error:
                print("Not sent:", error)
                continue
            command = format_jog_command(axis, increment)
            print("Sending:", command)
            arm.send_msg(command, wait_ok=True, wait_idle=True)
            print_status(arm)
    finally:
        arm.disconnect()


if __name__ == "__main__":
    main()
