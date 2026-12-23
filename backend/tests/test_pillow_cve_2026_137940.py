"""Regression coverage for Pillow CVE-2026-137940.

The dependency is pinned to the upstream Pillow commit that fixes this
integer-overflow crash. Keep this test when updating the source pin.
"""
from packaging.version import Version
from PIL import Image, ImageMath, __version__


def test_pillow_contains_the_upstream_cve_fix() -> None:
    assert Version(__version__) >= Version("13.1.0.dev0")


def test_imagemath_int32_min_division_and_modulo_do_not_crash() -> None:
    minimum = Image.new("I", (1, 1), -(2**31))
    minus_one = Image.new("I", (1, 1), -1)

    quotient = ImageMath.lambda_eval(
        lambda args: args["minimum"] / args["minus_one"],
        minimum=minimum,
        minus_one=minus_one,
    )
    remainder = ImageMath.lambda_eval(
        lambda args: args["minimum"] % args["minus_one"],
        minimum=minimum,
        minus_one=minus_one,
    )

    assert quotient.getpixel((0, 0)) == -(2**31)
    assert remainder.getpixel((0, 0)) == 0
