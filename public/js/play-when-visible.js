// Starts muted videos when they approach the viewport, so that visitors who never
// scroll to one do not download it.
(function () {
  var videos = document.querySelectorAll("video[data-play-when-visible]");

  function play(video) {
    var started = video.play();
    if (started) {
      // Autoplay can be refused (for example in power saving modes); the poster stays.
      started.catch(function () {});
    }
  }

  if (!("IntersectionObserver" in window)) {
    videos.forEach(play);
    return;
  }

  var observer = new IntersectionObserver(function (entries) {
    entries.forEach(function (entry) {
      if (entry.isIntersecting) {
        play(entry.target);
      } else {
        entry.target.pause();
      }
    });
  }, { rootMargin: "200px" });

  videos.forEach(function (video) {
    observer.observe(video);
  });
}());
