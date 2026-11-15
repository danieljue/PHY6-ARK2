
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



# Mapping mount points to NFS
sudo apt update
sudo apt install nfs-utils (this fails, see https://ubuntuforums.org/showthread.php?t=1887256)
sudo apt update && sudo apt install nfs-common -y

sudo systemctl start rpc-statd 
sudo mkdir /mnt/ta
sudo mount -t nfs 192.0.2.11:/srv/archive/data /mnt/ta
or for a specific UID:
sudo mount -t nfs -o uid=1000 192.0.2.11:/srv/archive/data /mnt/ta


Needed to make TrueNas use nfs3, uid of archive on wsl and archive on nas match.

To force unmount 
sudo umount -f /mnt/ta
To see what is using a mount:
sudo lsof +D /mnt/ta

To shutdown the WSL Ubuntu image:
wsl.exe -t Ubuntu

Then open a new terminal to restart it.  Mount should be gone.


# Can't Log in?

ES won't start if it thinks there's not enough disk space.  You need to do the NFS mount in WSL above.

set -o allexport; source .env; set +o allexport

# when restarting from a cold wsl
Need to be on the ethernet connection, doesn't work well from WIFI
Also make sure portmaster is disabled as it doesn't play nice with WSL

(Test that mount is not working)
 ls /mnt/ta
(should see nothing)


sudo systemctl start rpc-statd 
(mnt/ta dir was already created, now mount to it)
sudo mount -t nfs 192.0.2.11:/srv/archive/data /mnt/ta

(Test mount)
 ls /mnt/ta
(should see cache, es, media, redis)

(Start docker for desktop using the windows launcher)

(start docker image)
docker compose build && docker compose up



# Problem 2/26/2024
Most thumbnails do not show up in the UI
I went down the path of this being an NFS permissions error
Sure enough, some thumbnails/videos were owned by Nobody, some by root (id 3000?), some by archive (id 1000)
I went through and chowned everything to 3000:root and gave them rwx on everything.

Now NONE of the thumbnails or videos get shown.
In the browser these come up at error 404.
      
      Tried
      - HOST_UID=0
      - HOST_GID=0

      Tried
    - HOST_UID=3000
      - HOST_GID=0


      Tried:
      Change the channel thumbnails to archive:root (1000:root)
      Didn't help

      Tried removing any extra lines like allowed hosts and casting
      Changed ta host to just localhost

      Tried changing host uid gid to 0, 0

      Tried adding the TrueNAS archive user (uid 1000) to the full control on the acls for the ta dataset, recursive.

    Looked at old terminal log, where some files were archive:archive and 770 permissions
      Tried changing ownership of cache to 1000:1000, recursive


After trying many things, what seemed to make it work was dismounting the NFS share and remounting it using the standard sudo command.  The version of the command that specifies the UID did not work, WSL didn't think that option was valid.

One way I dug deeper:
Started the app with the docker compose command as usual.  Even if it sort of fails, we can get into an interactive shell.
By using docker-compose ps , I can get a list of running containers.

The using docker exec -it <container_id> sh, i.e.
docker exec -it tubearchivist sh

I was able to cd into the root of the container and poke around on the mounted nfs shares.  As of right now the cache is owned by 1000:1000 and the /youtube mount (ta/media) is owned by root:root 
Also whoami returns root.

At this point, the program works and all thumbnails show up, and I can watch the videos which are in the /youtube mount.

So far so good. 2024/02/27

One thing that might have happened is that directories were created during a time when NFS wasn't mounted correctly. on or about 2/26
Since it was left idle, it started grabbing thumbnails as it scanned for new videos.
It put these in an actual local directory under /mnt/ta instead of an nfs mount there.  When I noticed this earlier, I moved those cache directories by moving /mnt/ta to /mnt/data2, and then remaking /mnt/ta and re-doing the nfs mount.

One other thing I may have just noticed, is that when you have several WSL terminals open, they kind of behave like CMD prompts for environment variables.  One WSL terminal does not know that an NFS mount has happened.
New ones will.  I need to test this again to make sure it's true.



# Updating YT-DLP
Getting the nightly version
pip install -U --pre yt-dlp


# Problem 4/25/24:
mount.nfs: Protocol not supported
Make sure you're on the ethernet not wifi, restart rpc-statd (idk if that helped.)
Then sudo mount like before.  Takes a few minutes for it to work.


# problem 6/27/24:
Forced restart of machine because of various crashes running arma/comms/etc.  Lots of updates happened, to docker as well.
Had issues with cache nfs mount not being recognized by TA, and failing the TA startup check that I had added.
Deleted some fake stub dirs under /mnt/data/cache
did apt update
restarted the mount service
recreated the mount using "restart from cold" instructions
tested that ll worked and saw the nfs share files


Then I had this issue 
https://stackoverflow.com/questions/72695311/failure-starting-docker-container-failed-to-create-shim-task-oci-runtime-crea

interestingly, this seemed to hang my wsl terminal in vscode, except for ctrl-c.  So started a new window.
Tried this command set, notice it has dashes:

docker-compose down
docker-compose up

The command above seemed to delete/stop some shim process.
While this was going on, docker windows is of course running, and has been in wsl2 mode.

This seems to work now, cache dirs are working.

This ^ happened again on 9/11/24, cache/backups cache/channels etc weren't being "seen".  The issue may have been that after the WSL mounting of NFS drives, I started the old TA container from the Docker GUI, instead of using the command line for docker up.  Later I stopped the Docker GUI container instance, and did docker up in the WSL.  Perhaps this was a shim instance again that was still running from the Docker GUI, causing it not to work.  I did docker compose down and saw it did stop some stuff.  Still did not work.
Going to try restarting the docker engine.

# Problem 7/7/2024:
Occasionally TA dies, stops responding and then restarts the UI thread.

Occasionally if the GLUTUN dies (can't find a good connection) Then Docker engine will need to be forcefully restarted. (Asking it to stop the container doesn't work.)


To fix: this startup warning has been around for a while, could manually re-download these to make sure the videos are there.


2024-07-07 15:49:49 tubearchivist    | did not find expected video at /youtube/UCeXsoyX2sa2MllmfSsSVAmA/PleOwfCxZMI.mp4
2024-07-07 15:49:49 tubearchivist    | did not find expected video at /youtube/UCwkXzRIGT9jHTYNcm2TGCIw/dqg2CBsI4KA.mp4
2024-07-07 15:49:49 tubearchivist    | did not find expected video at /youtube/UCJOgD1D5B7rT8LzE_OAn_pw/3sisBCC4TzA.mp4
2024-07-07 15:49:49 tubearchivist    | did not find expected video at /youtube/UCUxesMwPc38gIKN39L6nfig/5nfI6fPa2iM.mp4
2024-07-07 15:49:49 tubearchivist    | did not find expected video at /youtube/UCUxesMwPc38gIKN39L6nfig/ubSFWuH630g.mp4
2024-07-07 15:49:49 tubearchivist    | did not find expected video at /youtube/UCUxesMwPc38gIKN39L6nfig/T6DWYbo9SSw.mp4
2024-07-07 15:49:49 tubearchivist    | did not find expected video at /youtube/UCUxesMwPc38gIKN39L6nfig/FIWKssNrCJQ.mp4
2024-07-07 15:49:49 tubearchivist    | did not find expected video at /youtube/UCUxesMwPc38gIKN39L6nfig/ROkRnyOM45E.mp4
2024-07-07 15:49:49 tubearchivist    | did not find expected video at /youtube/UCUxesMwPc38gIKN39L6nfig/10WFc8TjNUM.mp4
2024-07-07 15:49:49 tubearchivist    | did not find expected video at /youtube/UCUxesMwPc38gIKN39L6nfig/QoeMu3_Bk2w.mp4
2024-07-07 15:49:49 tubearchivist    | did not find expected video at /youtube/UCUxesMwPc38gIKN39L6nfig/5G3j9aN1FGk.mp4
2024-07-07 15:49:49 tubearchivist    | did not find expected video at /youtube/UCUxesMwPc38gIKN39L6nfig/49I0fKrheiQ.mp4
2024-07-07 15:49:49 tubearchivist    | did not find expected video at /youtube/UCUxesMwPc38gIKN39L6nfig/r5H8aJ82Pdg.mp4
2024-07-07 15:49:49 tubearchivist    | did not find expected video at /youtube/UCUxesMwPc38gIKN39L6nfig/mj8YccYzsto.mp4
2024-07-07 15:49:49 tubearchivist    | did not find expected video at /youtube/UCnB-4tzkoq6aNaiTBSo-fFg/No8mscALcGU.mp4
2024-07-07 15:49:49 tubearchivist    | did not find expected video at /youtube/UCnB-4tzkoq6aNaiTBSo-fFg/6RYKxKfNkMQ.mp4
2024-07-07 15:49:49 tubearchivist    | did not find expected video at /youtube/UCnB-4tzkoq6aNaiTBSo-fFg/vds3xhXOAew.mp4
2024-07-07 15:49:49 tubearchivist    | did not find expected video at /youtube/UCnB-4tzkoq6aNaiTBSo-fFg/g-ckVzHDArM.mp4