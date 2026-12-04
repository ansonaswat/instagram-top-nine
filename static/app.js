const lookup = document.querySelector("#lookup");
const local = document.querySelector("#local");
const files = document.querySelector("#files");
const counts = document.querySelector("#counts");
const statusMessage = document.querySelector("#status");
const result = document.querySelector("#result");
const placeholder = document.querySelector("#placeholder");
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
  try {
    await work();
  } catch (error) {
    setStatus(error.message, true);
  } finally {
    busy = false;
    button.disabled = false;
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
      if (response.status === 503) document.querySelector("#import").open = true;
      throw new Error(error.error || "The lookup failed. Try again later.");
    }
    const data = JSON.parse(response.headers.get("X-Collage-Ranking"));
    const name = query.get("handle").trim().replace(/^@/, "");
    showCollage(await response.blob(), data.posts, name + "-top-nine-" + query.get("year") + ".png");
    setStatus(data.unranked ? data.unranked + " posts had unavailable like counts." : "");
  });
});

files.addEventListener("change", () => {
  const invalid = files.files.length > 50;
  files.setCustomValidity(invalid ? "Select up to 50 images." : "");
  counts.replaceChildren();
  if (invalid) {
    files.reportValidity();
    return;
  }
  for (const file of files.files) {
    const label = document.createElement("label");
    label.textContent = file.name;
    const count = document.createElement("input");
    count.type = "number";
    count.min = "0";
    count.step = "1";
    count.max = String(Number.MAX_SAFE_INTEGER);
    count.required = true;
    count.placeholder = "Likes";
    count.setAttribute("aria-label", "Likes for " + file.name);
    label.append(count);
    counts.append(label);
  }
});

local.addEventListener("submit", (event) => {
  event.preventDefault();
  generate(local, async () => {
    const inputs = [...counts.querySelectorAll("input")];
    const posts = [...files.files].map((file, i) => ({file, likes: inputs[i].valueAsNumber}))
      .sort((a, b) => b.likes - a.likes).slice(0, 9);
    const canvas = document.createElement("canvas");
    canvas.width = canvas.height = 2400;
    const ctx = canvas.getContext("2d");
    ctx.fillStyle = "#f6f2e9";
    ctx.fillRect(0, 0, 2400, 2400);
    ctx.imageSmoothingQuality = "high";
    setStatus("Creating your collage from saved images…");
    for (const [i, post] of posts.entries()) {
      let image;
      try {
        image = await createImageBitmap(post.file);
      } catch {
        throw new Error("Could not open " + post.file.name + ".");
      }
      const side = Math.min(image.width, image.height);
      ctx.drawImage(image, (image.width - side) / 2, (image.height - side) / 2,
        side, side, 12 + i % 3 * 794, 12 + Math.floor(i / 3) * 794, 788, 788);
      image.close();
    }
    const png = await new Promise((resolve) => canvas.toBlob(resolve, "image/png"));
    if (!png) throw new Error("The browser could not create the PNG.");
    showCollage(png, posts, "instagram-top-nine.png");
    setStatus(posts.length < 9 ? "Created a collage with " + posts.length + " images." : "");
  });
});
