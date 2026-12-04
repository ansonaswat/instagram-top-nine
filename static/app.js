const form = document.querySelector("form");
const statusMessage = document.querySelector("#status");
const result = document.querySelector("#result");
const download = document.querySelector("#download");
const ranking = document.querySelector("#ranking");
form.elements.year.max = form.elements.year.value = new Date().getUTCFullYear();
let previewUrl;

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = form.querySelector("button");
  const query = new URLSearchParams(new FormData(form));
  button.disabled = true;
  result.hidden = true;
  statusMessage.classList.remove("error");
  statusMessage.textContent = "Checking Instagram posts and creating your collage…";
  try {
    const response = await fetch("/api/collage?" + query + "&format=png");
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw new Error(error.error || "The lookup failed. Try again later.");
    }
    const data = JSON.parse(response.headers.get("X-Collage-Ranking"));
    if (previewUrl) URL.revokeObjectURL(previewUrl);
    previewUrl = URL.createObjectURL(await response.blob());
    document.querySelector("#collage").src = download.href = previewUrl;
    download.download = query.get("handle").trim().replace(/^@/, "") + "-top-nine-" + query.get("year") + ".png";
    ranking.replaceChildren(...data.posts.map((post) => {
      const item = document.createElement("li");
      const link = document.createElement("a");
      link.href = post.url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.textContent = post.likes.toLocaleString() + (post.likes === 1 ? " like" : " likes");
      item.append(link);
      return item;
    }));
    result.hidden = false;
    const notes = [];
    if (data.posts.length < 9) notes.push("Found " + data.posts.length + " ranked posts.");
    if (data.unranked) notes.push(data.unranked + " posts had unavailable like counts.");
    statusMessage.textContent = notes.join(" ");
  } catch (error) {
    statusMessage.classList.add("error");
    statusMessage.textContent = error.message;
  } finally {
    button.disabled = false;
  }
});
