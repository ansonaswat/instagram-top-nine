const lookup = document.querySelector("#lookup");
const statusMessage = document.querySelector("#status");
const result = document.querySelector("#result");
const placeholder = document.querySelector("#placeholder");
const progress = document.querySelector("#progress");
const download = document.querySelector("#download");
lookup.elements.year.max = lookup.elements.year.value = new Date().getUTCFullYear();
let previewUrl;
let busy = false;

function setStatus(message, error = false) {
  statusMessage.textContent = message;
  statusMessage.classList.toggle("error", error);
}

function showCollage(blob, posts, filename) {
  if (previewUrl) URL.revokeObjectURL(previewUrl);
  previewUrl = URL.createObjectURL(blob);
  document.querySelector("#collage").src = download.href = previewUrl;
  download.download = filename;
  document.querySelector("#ranking").replaceChildren(...posts.map((post) => {
    const item = document.createElement("li");
    const label = post.likes.toLocaleString() + (post.likes === 1 ? " like" : " likes");
    if (post.url) {
      const link = document.createElement("a");
      link.href = post.url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.textContent = label;
      item.append(link);
    } else {
      item.textContent = label;
    }
    return item;
  }));
  placeholder.hidden = true;
  result.hidden = false;
}

async function generate(form, work) {
  if (busy) return;
  busy = true;
  const button = form.querySelector("button");
  button.disabled = true;
  progress.hidden = false;
  try {
    await work();
  } catch (error) {
    setStatus(error.message, true);
  } finally {
    busy = false;
    button.disabled = false;
    progress.hidden = true;
  }
}

lookup.addEventListener("submit", (event) => {
  event.preventDefault();
  generate(lookup, async () => {
    const query = new URLSearchParams(new FormData(lookup));
    query.set("format", "png");
    setStatus("Checking Instagram posts and Reels…");
    const response = await fetch("/api/collage?" + query);
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw new Error(error.error || "The lookup failed. Try again later.");
    }
    const data = JSON.parse(response.headers.get("X-Collage-Ranking"));
    const name = query.get("handle").trim().replace(/^@/, "");
    setStatus("Loading your collage preview.");
    showCollage(await response.blob(), data.posts, name + "-top-nine-" + query.get("year") + ".png");
    setStatus(data.unranked ? data.unranked + " posts had unavailable like counts." : "");
  });
});
