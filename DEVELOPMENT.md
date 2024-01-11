
Switch to WSL
run this to build from source code, it will also re-download all the dependencies though.  Takes time.
Make sure you have internet access.

docker compose build --no-cache


Then to run in detached mode, 

docker compose up -d


As one command:

docker compose build --no-cache && docker compose up -d

Or using cache

docker compose build && docker compose up -d

https://www.youtube.com/watch?v=zkMRWDQV4Tg
docker build -t appimagename .
docker run -d -p 8000:8000 appimagename



Code for moving files in chrome inspector

// Custom :contains selector
function contains(selector, text) {
    const elements = document.querySelectorAll(selector);
    return Array.from(elements).filter(element => RegExp(text).test(element.textContent));
}

// Get all buttons with the text "Download now"
const downloadButtons = contains('button', 'Download now');

// Click each button with a delay of 1 second
downloadButtons.forEach((button, index) => {
    setTimeout(() => {
        button.click();
        console.log(`Clicked button with text: "${button.textContent}" and id: "${button.id}"`);
    }, index * 1000); // 1000 milliseconds = 1 second
});



