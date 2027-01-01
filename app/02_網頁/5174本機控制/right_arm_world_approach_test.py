"""Helper functions for world approach and absolute Cartesian formatting."""

ORIENTATION_TOLERANCE_DEG = 15.0


def format_absolute_move(x=None, y=None, z=None, a=None, b=None, c=None, speed=None):
    cmd = "M20 G90 G1"
    if x is not None:
        cmd += f" X{float(x):.2f}"
    if y is not None:
        cmd += f" Y{float(y):.2f}"
    if z is not None:
        cmd += f" Z{float(z):.2f}"
    if a is not None:
        cmd += f" A{float(a):.2f}"
    if b is not None:
        cmd += f" B{float(b):.2f}"
    if c is not None:
        cmd += f" C{float(c):.2f}"
    if speed is not None:
        cmd += f" F{int(speed * 60)}"
    return cmd


def predict_robot_xy(world_to_robot, world_x, world_y):
    if isinstance(world_to_robot, dict):
        a11 = world_to_robot.get("a11", 1.0)
        a12 = world_to_robot.get("a12", 0.0)
        a21 = world_to_robot.get("a21", 0.0)
        a22 = world_to_robot.get("a22", 1.0)
        tx = world_to_robot.get("tx", 0.0)
        ty = world_to_robot.get("ty", 0.0)
    elif isinstance(world_to_robot, (list, tuple)) and len(world_to_robot) >= 6:
        a11, a12, tx, a21, a22, ty = world_to_robot[:6]
    else:
        # Default affine scale / offset
        a11, a12, tx = 0.1, 0.0, -61.5
        a21, a22, ty = 0.0, 0.1, -13.8
    rx = float(a11) * float(world_x) + float(a12) * float(world_y) + float(tx)
    ry = float(a21) * float(world_x) + float(a22) * float(world_y) + float(ty)
    return rx, ry
