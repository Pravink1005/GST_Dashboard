from playwright.sync_api import sync_playwright
from PIL import Image, ImageDraw, ImageFont
import ddddocr

import random
import string
import time
import os


# ============================================================
# CONFIGURATION
# ============================================================

MAX_RETRIES = 3

HTML_FILE = "captcha_test.html"
CAPTCHA_FILE = "captcha.png"


# ============================================================
# CREATE LOCAL CAPTCHA
# ============================================================

def generate_captcha():

    # Generate 6 digits
    captcha_text = "".join(
        random.choices(string.digits, k=6)
    )

    width = 220
    height = 80

    image = Image.new(
        "RGB",
        (width, height),
        "white"
    )

    draw = ImageDraw.Draw(image)

    # Try Arial
    try:
        font = ImageFont.truetype(
            "arial.ttf",
            45
        )
    except:
        font = ImageFont.load_default()

    # Draw CAPTCHA digits
    draw.text(
        (35, 15),
        captcha_text,
        fill="black",
        font=font
    )

    # Add random noise
    for _ in range(250):

        x = random.randint(
            0,
            width - 1
        )

        y = random.randint(
            0,
            height - 1
        )

        draw.point(
            (x, y),
            fill="gray"
        )

    # Add random lines
    for _ in range(4):

        x1 = random.randint(0, width)
        y1 = random.randint(0, height)

        x2 = random.randint(0, width)
        y2 = random.randint(0, height)

        draw.line(
            (x1, y1, x2, y2),
            fill="gray",
            width=1
        )

    image.save(CAPTCHA_FILE)

    return captcha_text


# ============================================================
# CREATE LOCAL LOGIN HTML
# ============================================================

def create_test_page():

    html = """
<!DOCTYPE html>

<html>

<head>

<title>Local CAPTCHA Lab</title>

<style>

body {
    font-family: Arial;
    background: #f2f2f2;
}

.container {
    width: 420px;
    margin: 100px auto;
    padding: 30px;
    background: white;
    border-radius: 10px;
}

input {
    width: 100%;
    padding: 10px;
    margin: 8px 0;
    box-sizing: border-box;
}

button {
    padding: 10px 20px;
    cursor: pointer;
}

#captchaImage {
    display: block;
    margin: 15px 0;
    border: 1px solid #ccc;
}

#message {
    margin-top: 15px;
    font-weight: bold;
}

</style>

</head>


<body>


<div class="container">

<h2>Local CAPTCHA Lab</h2>


<input
    id="username"
    placeholder="Username"
/>


<input
    id="password"
    type="password"
    placeholder="Password"
/>


<img
    id="captchaImage"
    src="captcha.png"
/>


<input
    id="captcha"
    placeholder="Enter CAPTCHA"
/>


<button id="reloadCaptcha">
    Refresh CAPTCHA
</button>


<button id="login">
    Login
</button>


<div id="message"></div>


</div>


<script>

document
.getElementById("reloadCaptcha")
.addEventListener("click", function() {

    document
    .getElementById("captchaImage")
    .src = "captcha.png?t=" + Date.now();

});


document
.getElementById("login")
.addEventListener("click", function() {

    const entered =
        document.getElementById("captcha").value;

    if (entered === window.correctCaptcha) {

        document
        .getElementById("message")
        .innerText =
            "LOGIN SUCCESS";

    } else {

        document
        .getElementById("message")
        .innerText =
            "Invalid CAPTCHA";

    }

});

</script>


</body>

</html>
"""

    with open(
        HTML_FILE,
        "w",
        encoding="utf-8"
    ) as file:

        file.write(html)


# ============================================================
# OCR
# ============================================================

def run_ocr(image_bytes):

    ocr = ddddocr.DdddOcr(
        show_ad=False
    )

    start = time.perf_counter()

    result = ocr.classification(
        image_bytes
    )

    end = time.perf_counter()

    elapsed = (
        end - start
    ) * 1000

    print(
        f"OCR result: {result}"
    )

    print(
        f"OCR time: {elapsed:.2f} ms"
    )

    return result


# ============================================================
# MAIN PLAYWRIGHT AUTOMATION
# ============================================================

def run_lab():

    # Create first CAPTCHA
    correct_captcha = generate_captcha()

    print("=" * 60)
    print("LOCAL CAPTCHA OCR LAB")
    print("=" * 60)

    print(
        "\nGenerated CAPTCHA:",
        correct_captcha
    )

    create_test_page()

    # Convert HTML file to absolute URL
    html_path = os.path.abspath(
        HTML_FILE
    )

    file_url = (
        "file:///"
        + html_path.replace("\\", "/")
    )

    with sync_playwright() as p:

        browser = p.chromium.launch(
            headless=False
        )

        page = browser.new_page()

        # ----------------------------------------------------
        # Open local page
        # ----------------------------------------------------

        print("\nOpening local test page...")

        page.goto(
            file_url
        )

        # ----------------------------------------------------
        # Login fields
        # ----------------------------------------------------

        page.locator(
            "#username"
        ).fill("SRS_Imp17")

        page.locator(
            "#password"
        ).fill("Oneplus2027$")

        # ----------------------------------------------------
        # RETRY LOOP
        # ----------------------------------------------------

        success = False

        for attempt in range(
            1,
            MAX_RETRIES + 1
        ):

            print("\n" + "-" * 60)

            print(
                f"Attempt {attempt}/{MAX_RETRIES}"
            )

            print("-" * 60)

            # ------------------------------------------------
            # Generate a new CAPTCHA
            # ------------------------------------------------

            correct_captcha = generate_captcha()

            print(
                "New CAPTCHA generated."
            )

            # Reload image
            page.locator(
                "#captchaImage"
            ).evaluate(
                "(img) => img.src = 'captcha.png?t=' + Date.now()"
            )

            page.wait_for_timeout(
                500
            )

            # ------------------------------------------------
            # Capture image from DOM
            # ------------------------------------------------

            captcha_element = page.locator(
                "#captchaImage"
            )

            captcha_bytes = (
                captcha_element.screenshot()
            )

            print(
                "CAPTCHA captured from DOM."
            )

            # ------------------------------------------------
            # Save captured image
            # ------------------------------------------------

            with open(
                f"captured_{attempt}.png",
                "wb"
            ) as f:

                f.write(
                    captcha_bytes
                )

            print(
                f"Saved captured_{attempt}.png"
            )

            # ------------------------------------------------
            # OCR
            # ------------------------------------------------

            predicted_text = run_ocr(
                captcha_bytes
            )

            # ------------------------------------------------
            # Fill CAPTCHA
            # ------------------------------------------------

            page.locator(
                "#captcha"
            ).fill(
                predicted_text
            )

            print(
                "OCR result entered into CAPTCHA field."
            )

            # ------------------------------------------------
            # Login
            # ------------------------------------------------

            page.locator(
                "#login"
            ).click()

            page.wait_for_timeout(
                500
            )

            # ------------------------------------------------
            # Check result
            # ------------------------------------------------

            message = page.locator(
                "#message"
            ).inner_text()

            print(
                "Server response:",
                message
            )

            if message == "LOGIN SUCCESS":

                print("\n" + "=" * 60)
                print("SUCCESS")
                print("=" * 60)

                print(
                    "CAPTCHA solved by local OCR."
                )

                success = True

                break

            else:

                print(
                    "OCR result was incorrect."
                )

                if attempt < MAX_RETRIES:

                    print(
                        "Refreshing CAPTCHA..."
                    )

                    page.locator(
                        "#captcha"
                    ).fill("")

                    page.wait_for_timeout(
                        500
                    )

        # ====================================================
        # FINAL RESULT
        # ====================================================

        print("\n" + "=" * 60)

        if success:

            print(
                "FINAL RESULT: LOGIN SUCCESS"
            )

        else:

            print(
                "FINAL RESULT: FAILED AFTER RETRIES"
            )

        print("=" * 60)

        input(
            "\nPress ENTER to close browser..."
        )

        browser.close()


# ============================================================
# START
# ============================================================

if __name__ == "__main__":

    run_lab()