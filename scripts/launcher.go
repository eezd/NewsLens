// NewsLens 发行包的宿主机入口。应用和浏览器始终在 Linux 容器运行。
package main

import (
	"fmt"
	"os"
	"os/exec"
	"runtime"
)

var version, revision string

func main() {
	if len(os.Args) == 2 && os.Args[1] == "version" {
		fmt.Printf("NewsLens %s %s %s/%s\n", version, revision, runtime.GOOS, runtime.GOARCH)
		return
	}
	if len(os.Args) != 3 || (os.Args[1] != "api" && os.Args[1] != "worker") {
		fmt.Fprintln(os.Stderr, "NewsLens version | api <env-file> | worker <env-file>")
		os.Exit(2)
	}
	role := os.Args[1]
	args := []string{"run", "--rm", "--init", "--name", "newslens-" + role, "--platform", "linux/" + runtime.GOARCH, "--env-file", os.Args[2]}
	if role == "api" {
		args = append(args, "-p", "127.0.0.1:15040:15040")
	} else {
		args = append(args, "--network", "container:newslens-api", "--shm-size=1g", "--mount", "type=volume,src=newslens-browser,dst=/opt/newslens/var/browser")
	}
	args = append(args, "git.134333.xyz/eezd/newslens:"+version)
	if role == "worker" {
		args = append(args, "python", "-m", "app.worker")
	}
	docker := exec.Command("docker", args...)
	docker.Stdout, docker.Stderr = os.Stdout, os.Stderr
	if err := docker.Run(); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
