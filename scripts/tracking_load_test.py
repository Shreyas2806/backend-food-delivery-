"""Exercise multiple real customer orders and concurrent SSE devices."""
if __package__:
    from .simulate_tracking import main
else:
    from simulate_tracking import main


if __name__ == "__main__":
    main(load=True)
