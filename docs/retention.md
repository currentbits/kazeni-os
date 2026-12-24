# CI retention

Open **Mission Control → Continuous integration → Retention** to manage local CI output for the current project. Kazeni keeps these files by default. To free disk space automatically, choose which outputs to remove, set their minimum age, and choose how many recent completed runs to keep. Select **Automatically remove eligible CI outputs**, choose **Preview cleanup**, then choose **Save settings**.

The preview shows eligible runs, file counts and estimated allocated disk space. Files qualify after their run has finished and reached the minimum age, and only if the run falls outside the number of recent completed runs you chose to keep. The starting values are 30 days and ten completed runs. The estimate can differ from actual free space on filesystems with compression, snapshots or shared blocks.

Mission Control checks the open project during periodic maintenance. It applies the saved policy to the files eligible at each pass. Logs include step output and worker logs. Artifact cleanup removes the private copies from eligible runs. Save any artifact you want to keep using **Save artifact…** before it expires.

Run history continues to show commits, job results, step outcomes, artifact hashes and approved dependency pins. When a [retry of failed jobs](ci.md#retry-only-what-failed) reuses a job, that job's logs and artifacts stay until the retry has expired as well. Active runs and worker-dispatched results are protected, including jobs a remote controller may still be tracking. Dependency cache files, checkouts, coding sessions and exported patches are outside CI output retention.

To stop future cleanup, clear **Automatically remove eligible CI outputs** and save. Cleanup permanently deletes the selected output files.
