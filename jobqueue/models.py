from django.db import models


class DeadLetterEmail(models.Model):
    """Stores jobs that exhausted all retries — for manual inspection/replay."""
    to_email = models.EmailField()
    subject = models.CharField(max_length=255)
    body = models.TextField()
    last_error = models.TextField()
    attempts = models.PositiveIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"DeadLetter<{self.to_email}, attempts={self.attempts}>"
